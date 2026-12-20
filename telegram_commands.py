from __future__ import annotations

import asyncio
import agent_logging
import functools
import html
import io
import logging
import math
import os
import re as _re
import secrets
import time
from datetime import datetime as _dt
from typing import TYPE_CHECKING, Any

from prompt_registry import PromptRecord, SearchPage

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import ContextTypes
from sub_agent_registry import get_registry as _get_agent_registry
from turn_completion import await_to_completion

# Refusals shown while the shared interactive session is reserved.
RESUME_BUSY_TEXT = "⚠️ Agent is currently running. Wait for it to finish or /stop it first."
SESSION_BUSY_TEXT = "⚠️ Agent is busy. Wait for the current operation to finish."


if TYPE_CHECKING:
    from model_registry import EffortState, ModelRegistry
    from telegram_formatter import CatalogRenderResult
    from telegram_models_browse import CatalogSnapshot
    from telegram_interface import TelegramInterface

    assert TelegramInterface

logger = logging.getLogger(__name__)


def _log_ui_failure(
    msg: str, exc: BaseException, *, level: int = logging.WARNING, **fields: object
) -> None:
    """Record a handled command failure with ``error_type``/``err`` as fields (design D8)."""
    agent_logging.log_failure(
        __name__, msg, agent_logging.classify_failure(exc), level=level, **fields
    )


def _log_class_only(msg: str, exc: BaseException) -> None:
    """Record a handled registry failure by ``error_type`` only (design D8).

    Registry causes may carry credential, path or provider detail, so the
    exception message is never formatted or logged. When ``error_type`` is
    a registry code, the exception class is added as ``cause``.
    """
    failure = agent_logging.classify_failure(exc, with_message=False)
    cause = type(exc).__name__
    fields = {"cause": cause} if failure.error_type != cause else {}
    agent_logging.log_failure(__name__, msg, failure, with_message=False, **fields)


def _require_auth(fn):
    """Decorator: reject unauthorized callers before running a command."""
    @functools.wraps(fn)
    async def _wrapper(
        iface: "TelegramInterface", update: Update, ctx: ContextTypes.DEFAULT_TYPE
    ) -> None:
        user = update.effective_user
        if user is None:
            logger.debug("Dropping %s update without effective_user", "_require_auth")
            return
        if not iface._is_authorized(user.id):
            await iface._send_unauthorized(update)
            return
        return await fn(iface, update, ctx)
    return _wrapper


def _truncate_desc(text: str, limit: int = 80) -> str:
    """Normalize whitespace, HTML-escape, and truncate for display."""
    normalized = " ".join(html.escape(text).split())
    if len(normalized) > limit:
        return normalized[: limit - 1] + "…"
    return normalized


_ENV_REDACT_KEYWORDS = {"KEY", "TOKEN", "SECRET", "PASSWORD", "PASSWD", "API", "CREDENTIAL", "AUTH"}

_CREDENTIAL_URL_RE = _re.compile(r"[a-zA-Z][a-zA-Z0-9+.\-]*://[^@\s]{1,200}@")


def _redact_env_var(name: str, value: str) -> str:
    """Return '***' when the var name looks like a secret or value contains embedded credentials."""
    if any(kw in name.upper() for kw in _ENV_REDACT_KEYWORDS):
        return "***"
    if _CREDENTIAL_URL_RE.search(value):
        return "***"
    return value


def _tool_entry(t) -> str:
    """Format one tool as a display line."""
    return f"  • <code>{html.escape(t.name)}</code> — {_truncate_desc(t.description)}"


def _fmt_stat(val: object, suffix: str = "") -> str:
    """Format a stat counter: negative int → 'N/A', int → comma-separated, other → escaped."""
    if isinstance(val, int) and val < 0:
        return "N/A"
    return f"{val:,}{suffix}" if isinstance(val, int) else html.escape(
        str(val) if val is not None else "N/A"
    )


def _registry_selection_label(iface: "TelegramInterface") -> str | None:
    """Return the root registry's current selection as plain (unescaped) text.

    Reads one ``registry.view()`` snapshot and never selects, refreshes, or
    persists anything. Returns ``None`` when no registry is wired, so callers
    keep their legacy ``llm_client`` label.
    """
    registry = getattr(iface, "model_registry", None)
    if registry is None:
        return None
    from telegram_formatter import _SELECTION_STATUS_LABELS

    view = registry.view()
    if view.selection_status == "active" and view.active_model_id:
        return view.active_model_id
    label = _SELECTION_STATUS_LABELS.get(view.selection_status, view.selection_status)
    if view.remembered_model_id:
        return f"{label} ({view.remembered_model_id})"
    return label


@_require_auth
async def cmd_start(iface: "TelegramInterface", update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    await update.effective_message.reply_text(
        "👋 Home Server Agent ready.\n"
        "Send me a command like:\n"
        "  • <b>check disk usage</b>\n"
        "  • <b>show CPU temperature</b>\n"
        "  • <b>are my Docker containers running?</b>\n\n"
        "Use /help for more info.",
        parse_mode=ParseMode.HTML,
    )


@_require_auth
async def cmd_help(iface: "TelegramInterface", update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    await update.effective_message.reply_text(
        "🤖 <b>Home Server Agent</b>\n\n"
        "Just send a natural language request, e.g.:\n"
        "  <code>check disk usage</code>\n"
        "  <code>show system health</code>\n"
        "  <code>how much RAM is free?</code>\n\n"
        "<b>Commands:</b>\n"
        "  /status   — agent status, uptime, token usage\n"
        "  /context  — show estimated input tokens and compaction threshold\n"
        "  /tools    — list available tools\n"
        "  /models  — browse and switch LLM models (/models refresh to refresh now)\n"
        "  /effort  — show or set the active model's reasoning effort (/effort &lt;choice&gt;)\n"
        "  /mode    — set creativity mode (default / planner / explorer / resilient)\n"
        "  /mcp     — manage MCP servers (list / on / off / info)\n"
        "  /jobs    — list scheduled jobs; read-only views: <code>/jobs history &lt;tag&gt;</code>, <code>/jobs result &lt;execution-id&gt;</code>. "
        "Run results of jobs with notify on arrive as deferred, silent notices once the current turn is idle\n"
        "  /prompts — list recent prompts, or /prompts search &lt;query&gt; [Nd/Nh] [--status=&lt;S&gt;] [--trace=&lt;T&gt;] [--since=&lt;ISO&gt;] [--until=&lt;ISO&gt;] [--page=&lt;N&gt;], or /prompts show &lt;id&gt;\n"
        "  /reset   — save and clear task context (<code>/reset discard</code> to skip saving); also clears session grants\n"
        "  /resume  — resume an interrupted run from a saved checkpoint\n"
        "  /pair    — pairing token management\n"
        "  /myid    — show your Telegram user ID\n",
        parse_mode=ParseMode.HTML,
    )


@_require_auth
async def cmd_status(iface: "TelegramInterface", update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    uptime_secs = int(time.time() - iface._start_time)
    h = uptime_secs // 3600
    m = (uptime_secs % 3600) // 60
    s = uptime_secs % 60

    # One coherent read: the LLM label and the detail lines describe the same
    # active selection; ``None`` keeps the existing label path unchanged.
    registry = getattr(iface, "model_registry", None)
    details = registry.active_model_details() if registry is not None else None
    model_details_lines = ""
    if details is not None:
        from telegram_formatter import render_status_model_details

        llm_model = details.selector
        model_details_lines = render_status_model_details(details) + "\n"
    else:
        llm_model = _registry_selection_label(iface)
    if llm_model is None:
        if iface.llm_client:
            active = iface.llm_client.llm_cfg
            llm_model = f"{active.get('name', '')} / {active.get('model', 'N/A')}".lstrip("/ ")
        else:
            llm_model = "N/A"
    emb_cfg = iface._config.get("embeddings", {})
    emb_model = emb_cfg.get("model", "N/A")
    # Embeddings are configured independently of the chat selection; no
    # credential is resolved or inferred for this display line.
    emb_provider = emb_cfg.get("provider") or "N/A"

    tools_count = len(iface.tool_registry.all()) if iface.tool_registry else 0
    skills_count = iface.skill_registry.count() if iface.skill_registry else 0

    # Sub-agent count
    active_agents = _get_agent_registry().count()
    agents_line = f"\n🤖 Sub-agents: {active_agents} running" if active_agents > 0 else ""

    # Per-model token usage from shared registry
    token_line = ""
    if iface._usage_registry:
        today_usage = iface._usage_registry.get_today()
        if today_usage:
            rows = []
            max_model_len = max(len(m) for m in today_usage) if today_usage else 10
            col = max(max_model_len, 10)
            for model_name, u in sorted(today_usage.items()):
                pad = col - len(model_name)
                rows.append(
                    f"  {html.escape(model_name)}{' ' * pad}  "
                    f"{u['prompt']:,} + {u['completion']:,} = {u['total']:,}"
                )
            totals = iface._usage_registry.get_today_totals()
            rows.append(
                f"  {'─' * (col + 2)}\n"
                f"  {'Total':<{col}}  "
                f"{totals['prompt']:,} + {totals['completion']:,} = {totals['total']:,}"
            )
            token_line = "\n📊 <b>Token Usage Today (prompt + completion = total):</b>\n<pre>" + "\n".join(rows) + "</pre>"
    elif iface.llm_client:
        usage = iface.llm_client.get_today_usage()
        token_line = (
            f"\n📊 <b>Token Usage Today:</b>\n"
            f"  Prompt: {usage['prompt_tokens']:,}\n"
            f"  Completion: {usage['completion_tokens']:,}\n"
            f"  Total: {usage['total_tokens']:,}"
        )

    # Scheduler state
    scheduler_line = ""
    if iface.scheduler:
        jobs = iface.scheduler.list_jobs()
        enabled = sum(1 for j in jobs if j.get("enabled", True))
        total = len(jobs)
        sched_state = "enabled" if iface.scheduler.enabled else "disabled"
        scheduler_line = f"\n📅 Scheduler: <code>{sched_state}</code> | {enabled}/{total} jobs active"

    # Graph memory state
    graph_memory_line = ""
    _gm_store = getattr(iface, "_graph_memory_store", None)
    _gm_writer = getattr(iface, "_graph_memory_writer", None)
    _gm_cfg = iface._config.get("graph_memory", {})
    if _gm_cfg.get("enabled", False):
        if _gm_store is None:
            graph_memory_line = "\n🧠 Graph Memory: 🔴 failed (check logs)"
        else:
            loop = asyncio.get_running_loop()
            _ss = await loop.run_in_executor(None, _gm_store.get_stats)
            _ws = _gm_writer.get_stats() if _gm_writer is not None else {}
            _ents = _ss.get("entity_count", -1)
            _rels = _ss.get("relation_count", -1)
            _eps = _ss.get("episode_count", -1)
            _hits = _ss.get("retrieval_hits", 0)
            _misses = _ss.get("retrieval_misses", 0)
            _worker_ok = _ws.get("worker_alive", True)
            _q = _ws.get("queue_depth", 0)
            _wfails = _ws.get("write_failures", 0)
            _vidx = _ss.get("vector_index_ok", False)
            # Determine health state
            if _ents == 0 and _eps == 0:
                _health = "active-empty"
                _dot = "🟡"
            elif _hits > 0:
                _health = "active-used"
                _dot = "🟢"
            elif _ws.get("batches_processed", 0) > 0 or _ws.get("episodes_stored", 0) > 0:
                _health = "active-learning"
                _dot = "🟢"
            else:
                _health = "active"
                _dot = "🟢"
            if not _worker_ok or _wfails > 0 or not _vidx:
                _health += "-degraded"
                _dot = "🟠"
            _counts = (
                f"{_ents:,} entities · {_rels:,} facts · {_eps:,} episodes"
                if _ents >= 0 else "counts unavailable"
            )
            _writer_info = f"writer {'ok' if _worker_ok else 'stopped'}, queue {_q}"
            graph_memory_line = (
                f"\n🧠 Graph Memory: {_dot} <code>{html.escape(_health)}</code> | "
                f"{_counts} | "
                f"hits {_hits} / misses {_misses} | {_writer_info}"
            )

    # Current server time
    now_str = _dt.now().strftime("%Y-%m-%d %H:%M:%S")

    mode = _current_mode(iface)

    _step_interval = iface._config.get("agent", {}).get("step_notify_interval", 30)
    if _step_interval:
        milestone_line = f"\n⏱ Milestone notifications: every <code>{_step_interval}</code> steps"
    else:
        milestone_line = "\n⏱ Milestone notifications: disabled"

    await update.effective_message.reply_text(
        f"✅ <b>Agent Status</b>\n\n"
        f"🕐 Time: <code>{now_str}</code>\n"
        f"⏱ Uptime: <code>{h}h {m}m {s}s</code>\n"
        f"🤖 LLM: <code>{html.escape(llm_model)}</code>\n"
        f"{model_details_lines}"
        f"🔍 Embeddings: <code>{html.escape(emb_model)}</code> (provider: <code>{html.escape(emb_provider)}</code>)\n"
        f"🔐 Security: <code>{html.escape(iface.security_mode)}</code>\n"
        f"🎭 Mode: <code>{html.escape(mode)}</code> — <i>{html.escape(_MODE_DESCRIPTIONS.get(mode, ''))}</i>\n"
        f"👥 Authorized users: {len(iface.allowed_ids)}\n"
        f"🔧 Tools: {tools_count} | 📚 Skills: {skills_count}"
        f"{agents_line}"
        f"{scheduler_line}"
        f"{milestone_line}"
        f"{graph_memory_line}"
        f"{token_line}",
        parse_mode=ParseMode.HTML,
    )


def _fmt_context_row(label: str, tokens: int) -> str:
    """Format one estimated-input category row for the ``/context`` table."""
    return f"{label:<14} {_fmt_stat(tokens):>10}"


@_require_auth
async def cmd_context(
    iface: "TelegramInterface", update: Update, ctx: ContextTypes.DEFAULT_TYPE
) -> None:
    """Show the estimated input token profile against the compaction threshold."""
    monitor = getattr(iface.agent, "context_monitor", None) if iface.agent else None
    snapshot = monitor.read() if monitor is not None else None

    if snapshot is None:
        await update.effective_message.reply_text(
            "<b>Context Profile</b>\n"
            "No context snapshot available yet. The agent hasn't run.",
            parse_mode=ParseMode.HTML,
        )
        return

    if snapshot.model_id:
        # The run's own pinned identity, never the registry's current selection.
        heading_label = f"model: {html.escape(snapshot.model_id)}"
    else:
        selection_label = _registry_selection_label(iface)
        if selection_label is not None:
            heading_label = f"current selection: {html.escape(selection_label)}"
        elif iface.llm_client:
            active = iface.llm_client.llm_cfg
            model_name = f"{active.get('name', '')} / {active.get('model', 'N/A')}".lstrip("/ ")
            heading_label = f"model: {html.escape(model_name)}"
        else:
            heading_label = "model: N/A"

    live_indicator = (
        f"🔴 LIVE (turn {snapshot.turn})"
        if snapshot.is_live
        else f"⚪ idle (last run turn {snapshot.turn})"
    )

    total = snapshot.system_prompt_tokens + snapshot.chat_history_tokens + snapshot.tool_defs_tokens
    rows = "\n".join([
        _fmt_context_row("System prompt", snapshot.system_prompt_tokens),
        _fmt_context_row("Chat history", snapshot.chat_history_tokens),
        _fmt_context_row("Tool defs", snapshot.tool_defs_tokens),
        _fmt_context_row("Total", total),
    ])

    server_lines = []
    for server, tokens in sorted(snapshot.tool_defs_by_server.items()):
        server_lines.append(f"  {html.escape(server)}: {_fmt_stat(tokens)}")
    servers_block = "\n".join(server_lines) if server_lines else "  <i>No tool servers</i>"

    message = (
        f"<b>Context Profile</b> — {heading_label}\n"
        f"{live_indicator}\n\n"
        f"<pre>{rows}</pre>\n\n"
        f"Compaction threshold: {_fmt_stat(snapshot.compaction_threshold)} tokens\n\n"
        f"<b>Tool defs by server:</b>\n{servers_block}"
    )

    await update.effective_message.reply_text(
        message,
        parse_mode=ParseMode.HTML,
    )


@_require_auth
async def cmd_stop(iface: "TelegramInterface", update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if iface.agent:
        iface.agent.cancel()
        _get_agent_registry().cancel_all_managed()
        await update.effective_message.reply_text(
            "🛑 Stop signal sent — main agent and all sub-agents cancelling."
        )
    else:
        await update.effective_message.reply_text("ℹ️ No active agent to stop.")


@_require_auth
async def cmd_resume(iface: "TelegramInterface", update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Resume an interrupted run from a saved checkpoint."""
    # Early refusal while the shared session is busy; the runner repeats the
    # check at final admission.
    if iface._session_busy():
        await update.effective_message.reply_text(RESUME_BUSY_TEXT)
        return

    # Get checkpoint store from agent
    checkpoint_store = getattr(iface.agent, 'checkpoint_store', None) if iface.agent else None
    if checkpoint_store is None:
        await update.effective_message.reply_text(
            "No unfinished runs to resume."
        )
        return

    checkpoints = checkpoint_store.list_eligible()
    if not checkpoints:
        await update.effective_message.reply_text(
            "No unfinished runs to resume."
        )
        return

    # Parse args
    args = ctx.args or []
    if args and args[0].isdigit():
        idx = int(args[0]) - 1  # 1-indexed
        if idx < 0 or idx >= len(checkpoints):
            await update.effective_message.reply_text(
                "❌ Invalid checkpoint number. Use /resume to list available checkpoints."
            )
            return
        checkpoint = checkpoints[idx]
    elif len(checkpoints) == 1:
        checkpoint = checkpoints[0]
    else:
        # List checkpoints
        lines = ["💾 <b>Unfinished runs:</b>\n"]
        for i, cp in enumerate(checkpoints, 1):
            goal = html.escape(cp.get("user_goal", "?")[:60])
            step = cp.get("step", "?")
            max_steps = cp.get("max_steps", "?")
            error_type = cp.get("error_info", {}).get("type", "unknown")
            created = cp.get("created_at", "?")
            lines.append(
                f"{i}. 🔄 <b>{goal}</b>\n"
                f"   Step {step}/{max_steps} • Error: {error_type} • {created}\n"
            )
        lines.append("\nUse <code>/resume N</code> to resume a specific checkpoint.")
        await update.effective_message.reply_text(
            "\n".join(lines),
            parse_mode=ParseMode.HTML,
        )
        return

    # Resume the run through the normal agent task path so it gets a
    # progress panel, typing indicator, prompt registry entry, and result
    # display — same UX as a normal message.
    goal = checkpoint.get("user_goal", "")
    trace_id = checkpoint.get("trace_id", "")
    step = checkpoint.get("step", 0)
    max_steps = checkpoint.get("max_steps", "?")

    # The runner reserves the session before announcing, and carries the
    # selected trace with this request only; a busy session refuses it.
    await iface._run_agent_task(
        update, ctx, goal,
        resume_from=trace_id,
        announcement=f"💾 Resuming: {html.escape(goal[:60])} (step {step}/{max_steps})",
    )


async def _report_worker_outcome(
    iface: "TelegramInterface", status_msg: Any, work: "asyncio.Future[Any]", failure_text: str,
) -> None:
    """Best-effort status edit for a finished worker whose waiter was cancelled."""
    if work.cancelled():
        return
    text = failure_text if work.exception() is not None else work.result()
    try:
        await iface._safe_edit(status_msg, text)
    except Exception as exc:  # noqa: BLE001 - best effort; the cancellation must propagate
        _log_ui_failure("Could not report session command outcome", exc)


@_require_auth
async def cmd_reset(iface: "TelegramInterface", update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if iface._session_busy():
        await update.effective_message.reply_text(SESSION_BUSY_TEXT)
        return
    async with iface._admitted_session():
        args = ctx.args or []
        discard = "discard" in [a.lower() for a in args]

        status_msg = await update.effective_message.reply_text(
            "🗑️ Discarding task context…" if discard else "💾 Saving task context…"
        )

        if iface.agent_reset_fn:
            loop = asyncio.get_running_loop()
            work = loop.run_in_executor(None, lambda: iface.agent_reset_fn(save=not discard))
            try:
                # The gate owner waits for the worker even if cancelled.
                result = await await_to_completion(work)
            except asyncio.CancelledError:
                await _report_worker_outcome(iface, status_msg, work, "❌ Reset failed.")
                raise
            except Exception:
                await iface._safe_edit(status_msg, "❌ Reset failed.")
                raise
            await iface._safe_edit(status_msg, result)
        else:
            await iface._safe_edit(status_msg, "✅ Context cleared.")


@_require_auth
async def cmd_compress(iface: "TelegramInterface", update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if iface._session_busy():
        await update.effective_message.reply_text(SESSION_BUSY_TEXT)
        return
    async with iface._admitted_session():
        status_msg = await update.effective_message.reply_text("🗜️ Compressing context…")

        if iface.agent_compress_fn:
            loop = asyncio.get_running_loop()
            work = loop.run_in_executor(None, iface.agent_compress_fn)
            try:
                # The gate owner waits for the worker even if cancelled.
                result = await await_to_completion(work)
            except asyncio.CancelledError:
                await _report_worker_outcome(iface, status_msg, work, "❌ Compression failed.")
                raise
            except Exception:
                await iface._safe_edit(status_msg, "❌ Compression failed.")
                raise
            await iface._safe_edit(status_msg, result)
        else:
            await iface._safe_edit(status_msg, "ℹ️ Compress not available.")


@_require_auth
async def cmd_verbose(iface: "TelegramInterface", update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    args = ctx.args or []
    if args:
        sub = args[0].lower()
        if sub == "on":
            iface._verbose = True
        elif sub == "off":
            iface._verbose = False
        else:
            await update.effective_message.reply_text(
                "Usage: <code>/verbose on</code> or <code>/verbose off</code>",
                parse_mode=ParseMode.HTML,
            )
            return
    else:
        iface._verbose = not iface._verbose  # toggle
    if iface._verbose:
        text = (
            "🔊 <b>Verbose mode on</b>\n"
            "<i>Each tool call and result will be sent as a separate message during task execution.</i>"
        )
    else:
        text = "🔇 <b>Verbose mode off</b>\n<i>Progress updates will edit a single status message.</i>"
    await update.effective_message.reply_text(text, parse_mode=ParseMode.HTML)


_STATUS_ICONS = {
    "running": "🔄",
    "done": "✅",
    "failed": "❌",
    "cancelled": "🛑",
}


def _fmt_prompt_elapsed(started_at: float, ended_at: float | None = None) -> str:
    """Format elapsed time as 'Xm Ys' or 'Ys'."""
    end = ended_at if ended_at is not None else time.time()
    elapsed = max(0, int(end - started_at))
    mins, secs = divmod(elapsed, 60)
    return f"{mins}m {secs}s" if mins else f"{secs}s"


_TIME_WINDOW_RE = _re.compile(r"^(\d+)([dh])$")
_VALID_STATUSES = {"running", "done", "failed", "cancelled"}
_SEARCH_LIMIT = 20


def _parse_prompts_search_args(args: list[str]) -> tuple[dict[str, Any], str, float | None]:
    """Parse the token list after ``search`` into search kwargs.

    Returns ``(search_kwargs, query, days)`` where *search_kwargs* contains
    ``status``, ``trace_id``, ``since``, ``until``, and ``offset`` derived from
    ``--page``. *query* is the joined positional tokens, and *days* is the
    optional relative time window (``7d`` → ``7``, ``12h`` → ``0.5``).
    """
    flags: dict[str, str] = {}
    positional: list[str] = []
    for token in args:
        if token.startswith("--") and "=" in token:
            eq = token.index("=")
            key = token[2:eq]
            value = token[eq + 1 :]
            if key in ("status", "trace", "since", "until", "page"):
                flags[key] = value
            else:
                positional.append(token)
        else:
            positional.append(token)

    days: float | None = None
    if positional:
        match = _TIME_WINDOW_RE.match(positional[-1])
        if match:
            value = int(match.group(1))
            unit = match.group(2)
            days = value if unit == "d" else value / 24
            positional = positional[:-1]

    query = " ".join(positional)

    search_kwargs: dict[str, Any] = {}
    if "status" in flags:
        search_kwargs["status"] = flags["status"]
    if "trace" in flags:
        search_kwargs["trace_id"] = flags["trace"]
    if "since" in flags:
        search_kwargs["since"] = flags["since"]
    if "until" in flags:
        search_kwargs["until"] = flags["until"]
    if "page" in flags:
        page = int(flags["page"])
        if page < 1:
            raise ValueError("page must be >= 1")
        search_kwargs["offset"] = (page - 1) * _SEARCH_LIMIT

    return search_kwargs, query, days


def _render_prompt_entry(rec: PromptRecord) -> str:
    """Render one prompt record as a display line matching the list format."""
    icon = _STATUS_ICONS.get(rec.status, "❓")
    elapsed = _fmt_prompt_elapsed(rec.started_at, rec.ended_at)
    sub_count = len(rec.sub_agent_ids)
    sa_info = f" · {sub_count} sub-agent{'s' if sub_count != 1 else ''}" if sub_count else ""
    ts = _dt.fromtimestamp(rec.started_at).strftime("%Y-%m-%d %H:%M")
    text_preview = _truncate_desc(rec.text, 80)
    return (
        f"<code>{html.escape(str(rec.prompt_id))}</code> {icon} <code>{html.escape(rec.status)}</code>\n"
        f"  📅 {ts} · ⏱ {elapsed}{sa_info}\n"
        f"  💬 {text_preview}"
    )


def _render_search_footer(page: SearchPage, limit: int, offset: int = 0) -> str:
    """Render pagination footer for a ``SearchPage`` result.

    Args:
        page: The search result page.
        limit: Page size used to compute total pages.
        offset: The offset that was requested (used to derive the current page).

    Returns:
        The appropriate footer text, or an out-of-range message when the
        requested offset is past the last page.
    """
    total_matched = page.total_matched
    total_pages = max(1, math.ceil(total_matched / limit))
    current_page = offset // limit + 1
    if offset >= total_matched:
        return f"📄 Page {current_page} is past the last page ({total_pages} pages total)."
    footer = f"📄 Page {current_page} of {total_pages}"
    if offset + len(page.results) < total_matched:
        footer += f" — use --page={current_page + 1} for next"
    return footer


@_require_auth
async def cmd_prompts(iface: "TelegramInterface", update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """List, search, or show prompt records."""
    registry = getattr(iface, "_prompt_registry", None)
    if registry is None:
        await update.effective_message.reply_text(
            "⚠️ Prompt registry not available.",
            parse_mode=ParseMode.HTML,
        )
        return

    args = ctx.args or []
    if args and args[0].lower() == "show":
        if len(args) < 2:
            await update.effective_message.reply_text(
                "Usage: /prompts show &lt;id&gt;",
                parse_mode=ParseMode.HTML,
            )
            return
        prompt_id = args[1]
        record = registry.show(prompt_id)
        if record is None:
            await update.effective_message.reply_text(
                f"❌ Prompt <code>{html.escape(prompt_id)}</code> not found.",
                parse_mode=ParseMode.HTML,
            )
            return
        icon = _STATUS_ICONS.get(record.status, "❓")
        elapsed = _fmt_prompt_elapsed(record.started_at, record.ended_at)
        started_ts = _dt.fromtimestamp(record.started_at).strftime("%Y-%m-%d %H:%M")
        if record.ended_at is None:
            ended_line = "Ended:  <i>(running)</i>"
        else:
            ended_ts = _dt.fromtimestamp(record.ended_at).strftime("%Y-%m-%d %H:%M")
            ended_line = f"Ended:  <code>{ended_ts}</code> ({elapsed})"
        sa_text = ", ".join(record.sub_agent_ids) if record.sub_agent_ids else "none"
        text = (
            f"📝 Prompt <code>{html.escape(record.prompt_id)}</code>\n"
            f"Status: {icon} <code>{html.escape(record.status)}</code>\n"
            f"Trace: <code>{html.escape(record.trace_id)}</code>\n"
            f"Started: <code>{started_ts}</code>\n"
            f"{ended_line}\n"
            f"Sub-agents: {html.escape(sa_text)}\n\n"
            f"Full text:\n{html.escape(record.text)}"
        )
        for chunk in iface._split_message(text):
            await update.effective_message.reply_text(chunk, parse_mode=ParseMode.HTML)
        return

    if args and args[0].lower() == "search":
        try:
            search_kwargs, query, days = _parse_prompts_search_args(args[1:])
        except ValueError as exc:
            await update.effective_message.reply_text(
                f"⚠️ Invalid page number: {html.escape(str(exc))}",
                parse_mode=ParseMode.HTML,
            )
            return

        if "status" in search_kwargs and search_kwargs["status"] not in _VALID_STATUSES:
            await update.effective_message.reply_text(
                f"⚠️ Invalid status '<code>{html.escape(search_kwargs['status'])}</code>'. "
                "Valid: running, done, failed, cancelled.",
                parse_mode=ParseMode.HTML,
            )
            return

        offset = search_kwargs.get("offset", 0)
        try:
            page = registry.search(query=query, days=days, limit=_SEARCH_LIMIT, **search_kwargs)
        except ValueError as exc:
            await update.effective_message.reply_text(
                f"⚠️ Invalid timestamp: {html.escape(str(exc))}",
                parse_mode=ParseMode.HTML,
            )
            return

        if page.total_matched == 0:
            await update.effective_message.reply_text(
                f"ℹ️ No prompts matching \"<code>{html.escape(query)}</code>\".",
                parse_mode=ParseMode.HTML,
            )
            return

        if not page.results:
            footer = _render_search_footer(page, _SEARCH_LIMIT, offset=offset)
            await update.effective_message.reply_text(footer, parse_mode=ParseMode.HTML)
            return

        lines = [f"🔍 Search results for \"<code>{html.escape(query)}</code>\" ({page.total_matched})\n"]
        for rec in page.results:
            lines.append(_render_prompt_entry(rec))
        lines.append("")
        lines.append(_render_search_footer(page, _SEARCH_LIMIT, offset=offset))
        for chunk in iface._split_message("\n".join(lines)):
            await update.effective_message.reply_text(chunk, parse_mode=ParseMode.HTML)
        return

    # Default: list recent prompts (unchanged behavior).
    recent = registry.list_recent(20)
    if not recent:
        await update.effective_message.reply_text(
            "ℹ️ No prompts recorded yet.",
            parse_mode=ParseMode.HTML,
        )
        return

    lines = [f"📝 <b>Recent Prompts</b> ({len(recent)})\n"]
    for rec in recent:
        lines.append(_render_prompt_entry(rec))
    lines.append("\n💡 <code>/prompts search &lt;query&gt;</code> or <code>/prompts show &lt;id&gt;</code>")

    for chunk in iface._split_message("\n".join(lines)):
        await update.effective_message.reply_text(chunk, parse_mode=ParseMode.HTML)


_MODES = ("default", "planner", "explorer", "resilient")
_MODE_DESCRIPTIONS: dict[str, str] = {
    "default": "Standard balanced behavior",
    "planner": "Adds structured planning rules to prompts",
    "explorer": "Adds exploration and investigation rules",
    "resilient": "Adds reflection-on-failure and recovery rules",
}


def _apply_mode(iface: "TelegramInterface", new_mode: str) -> None:
    """Persist ``new_mode`` to the in-memory config and update the live agent.

    Writes ``agent.mode`` and ``agent.creativity_mode`` in the in-memory config
    (this does not touch ``config.toml``, so it reverts to the file value on
    restart) and updates the live agent's ``creativity_mode``. Because each task
    snapshots its mode at start, the change takes effect from the next task.
    """
    agent_cfg = iface._config.setdefault("agent", {})
    agent_cfg["mode"] = new_mode
    agent_cfg["creativity_mode"] = new_mode
    # Update the live agent so the change takes effect from the next task.
    if getattr(iface, "agent", None) is not None:
        try:
            iface.agent.creativity_mode = new_mode
        except Exception as exc:  # noqa: BLE001
            _log_ui_failure("Live agent mode update failed", exc)


def _current_mode(iface: "TelegramInterface") -> str:
    """Return the effective creativity mode.

    Prefers the live agent's ``creativity_mode``, then the configured
    ``agent.creativity_mode`` (the key the agent is actually built from), then
    the legacy ``agent.mode``, falling back to ``"default"``.
    """
    agent_cfg = iface._config.get("agent", {})
    return (
        getattr(getattr(iface, "agent", None), "creativity_mode", None)
        or agent_cfg.get("creativity_mode")
        or agent_cfg.get("mode")
        or "default"
    )


@_require_auth
async def cmd_mode(iface: "TelegramInterface", update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Set the agent creativity mode, or show a selector when called without args."""
    args = ctx.args or []
    current_mode = _current_mode(iface)

    if args:
        requested = args[0].strip().lower()
        if requested not in _MODE_DESCRIPTIONS:
            valid_list = ", ".join(f"<code>{html.escape(m)}</code>" for m in _MODES)
            await update.effective_message.reply_text(
                f"❌ Unknown mode <code>{html.escape(requested)}</code>.\n"
                f"Valid modes: {valid_list}\n"
                "Usage: <code>/mode</code> to choose from a menu, or <code>/mode &lt;mode&gt;</code> to set explicitly.",
                parse_mode=ParseMode.HTML,
            )
            return
        _apply_mode(iface, requested)
        await update.effective_message.reply_text(
            f"🎭 <b>Mode: {html.escape(requested)}</b>\n"
            f"<i>{html.escape(_MODE_DESCRIPTIONS[requested])}</i>\n"
            f"<i>Takes effect from your next task.</i>",
            parse_mode=ParseMode.HTML,
        )
        return

    # No args: show current mode and a selector for the other modes.
    lines = [
        f"🎭 <b>Creativity Mode</b> (current: <code>{html.escape(current_mode)}</code>)",
        f"<i>{html.escape(_MODE_DESCRIPTIONS.get(current_mode, ''))}</i>\n",
    ]
    buttons = []
    for name in _MODES:
        active_icon = "✅" if name == current_mode else "⬜"
        lines.append(
            f"{active_icon} <b>{html.escape(name)}</b>: "
            f"<i>{html.escape(_MODE_DESCRIPTIONS.get(name, ''))}</i>"
        )
        if name != current_mode:
            buttons.append([InlineKeyboardButton(
                f"Switch to {name}",
                callback_data=f"mode:{name}",
            )])

    keyboard = InlineKeyboardMarkup(buttons) if buttons else None
    await update.effective_message.reply_text(
        "\n".join(lines),
        parse_mode=ParseMode.HTML,
        reply_markup=keyboard,
    )


def _scheduler_file_notice(iface: "TelegramInterface") -> str:
    """Return a plain-text scheduler file notice, if the scheduler exposes one."""
    accessor = getattr(iface.scheduler, "load_notice", None)
    notice = accessor() if callable(accessor) else None
    return notice if isinstance(notice, str) else ""


def _change_scheduled_job(iface: "TelegramInterface", action: str, tag: str) -> tuple[bool, str]:
    """Remove, pause, or resume a job; return ``(ok, plain-text reason)``.

    A real scheduler's class-declared core supplies the refusal or failure
    reason ("" for an unknown tag). Lightweight collaborators keep the
    boolean ``<action>_job`` path, with the scheduler file notice as reason.
    """
    core = getattr(type(iface.scheduler), "_change_job", None)
    if callable(core):
        ok, error, _attempted = core(iface.scheduler, action, tag)
        return ok, error
    ok = getattr(iface.scheduler, f"{action}_job")(tag)
    return ok, "" if ok else _scheduler_file_notice(iface)


def _job_change_status(tag: str, ok: bool, reason: str, done: str) -> str:
    """Return the HTML status line for a /jobs remove/pause/resume result."""
    safe_tag = html.escape(tag)
    if ok:
        return done.format(tag=safe_tag)
    if reason:
        return f"⚠️ {html.escape(reason)}"
    return f"❌ Job <code>{safe_tag}</code> not found."


async def _reply_jobs_list(iface: "TelegramInterface", message) -> None:
    """Fetch the current scheduler job list, format it, and reply in chunks."""
    jobs = iface.scheduler.list_jobs()
    text = iface._format_jobs_list(
        jobs, redactor=getattr(iface.scheduler, "selector_redactor", None),
    )
    notice = _scheduler_file_notice(iface)
    if notice:
        text = f"⚠️ {html.escape(notice)}\n{text}"
    for chunk in iface._split_message(text):
        await message.reply_text(chunk, parse_mode=ParseMode.HTML)


async def _reply_job_history(iface: "TelegramInterface", message, tag: str) -> None:
    """Reply with the retained execution history of ``tag`` (read-only, no agent)."""
    if not tag:
        await message.reply_text(
            "Usage: <code>/jobs history &lt;tag&gt;</code>",
            parse_mode=ParseMode.HTML,
        )
        return

    safe_tag = html.escape(tag)
    runs = await asyncio.to_thread(iface.scheduler.execution_log.history, tag)
    if not runs:
        defined = any(job.get("tag") == tag for job in iface.scheduler.list_jobs())
        text = (
            f"📜 Job <code>{safe_tag}</code> has no retained runs."
            if defined
            else f"❌ Unknown job <code>{safe_tag}</code>: it has no definition and no history."
        )
        await message.reply_text(text, parse_mode=ParseMode.HTML)
        return

    lines = [f"📜 <b>History for</b> <code>{safe_tag}</code> ({len(runs)} retained, newest first)\n"]
    for run in runs:
        status = html.escape(str(run["status"]))
        ts = html.escape(str(run["ts"]))
        if run["legacy"]:
            lines.append(f"• <i>legacy/partial — no execution ID</i> — {status} — {ts}")
        else:
            lines.append(f"• <code>{html.escape(run['run_id'])}</code> — {status} — {ts}")
    for chunk in iface._split_message("\n".join(lines)):
        await message.reply_text(chunk, parse_mode=ParseMode.HTML)


async def _reply_job_result(iface: "TelegramInterface", message, run_id: str) -> None:
    """Reply with one complete retained scheduled-run result (read-only, no agent).

    A result that fits in one Telegram message is sent as plain text, otherwise
    as a complete UTF-8 document named ``<run_id>.txt``.
    """
    from telegram_formatter import TELEGRAM_RENDERED_LIMIT, format_result_document

    if not run_id:
        await message.reply_text(
            "Usage: <code>/jobs result &lt;execution-id&gt;</code>",
            parse_mode=ParseMode.HTML,
        )
        return

    record = await asyncio.to_thread(iface.scheduler.execution_log.get_result, run_id)
    if record is None:
        await message.reply_text(
            f"⚠️ Result unavailable for <code>{html.escape(run_id)}</code>: "
            "it is unknown, has expired, or was not retained.",
            parse_mode=ParseMode.HTML,
        )
        return

    result = record.get("result") or ""
    if len(result) <= TELEGRAM_RENDERED_LIMIT:
        await message.reply_text(result or "(the run produced no output)")
        return

    buf = io.BytesIO(format_result_document(record))
    buf.name = f"{run_id}.txt"
    await message.reply_document(
        document=buf,
        filename=buf.name,
        caption=f"Full result for {run_id}",
    )


@_require_auth
async def cmd_jobs(iface: "TelegramInterface", update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not iface.scheduler:
        await update.effective_message.reply_text("Scheduler not available.")
        return

    args = ctx.args or []
    sub = args[0].lower() if args else ""
    tag = args[1] if len(args) > 1 else ""

    # /jobs history <tag> — read-only retained execution history
    if sub == "history":
        await _reply_job_history(iface, update.effective_message, tag)
        return

    # /jobs result <execution-id> — read-only complete retained result
    if sub == "result":
        await _reply_job_result(iface, update.effective_message, tag)
        return

    # /jobs reload — hot-reload scheduler.toml from disk
    if sub == "reload":
        result = iface.scheduler.reload()
        if result.get("error"):
            await update.effective_message.reply_text(
                f"⚠️ Scheduler reload failed.\n{html.escape(result['error'])}",
                parse_mode=ParseMode.HTML,
            )
            return
        text = (
            f"🔄 Scheduler reloaded.\n"
            f"  ✅ Active jobs: <b>{result['reloaded']}</b>\n"
            f"  ❌ Failed: <b>{result['failed']}</b>"
        )
        # A reload can succeed beside a malformed legacy job file; keep its notice visible.
        notice = _scheduler_file_notice(iface)
        if notice:
            text += f"\n⚠️ {html.escape(notice)}"
        await update.effective_message.reply_text(text, parse_mode=ParseMode.HTML)
        return

    # /jobs remove <tag>
    if sub == "remove":
        if not tag:
            await update.effective_message.reply_text(
                "Usage: <code>/jobs remove &lt;tag&gt;</code>",
                parse_mode=ParseMode.HTML,
            )
            return
        ok, reason = _change_scheduled_job(iface, "remove", tag)
        status = _job_change_status(tag, ok, reason, "🗑 Job <code>{tag}</code> removed.")
        await update.effective_message.reply_text(status, parse_mode=ParseMode.HTML)
        await _reply_jobs_list(iface, update.effective_message)
        return

    # /jobs pause <tag>
    if sub == "pause":
        if not tag:
            await update.effective_message.reply_text(
                "Usage: <code>/jobs pause &lt;tag&gt;</code>",
                parse_mode=ParseMode.HTML,
            )
            return
        ok, reason = _change_scheduled_job(iface, "pause", tag)
        status = _job_change_status(tag, ok, reason, "⏸ Job <code>{tag}</code> paused.")
        await update.effective_message.reply_text(status, parse_mode=ParseMode.HTML)
        await _reply_jobs_list(iface, update.effective_message)
        return

    # /jobs resume <tag>
    if sub == "resume":
        if not tag:
            await update.effective_message.reply_text(
                "Usage: <code>/jobs resume &lt;tag&gt;</code>",
                parse_mode=ParseMode.HTML,
            )
            return
        ok, reason = _change_scheduled_job(iface, "resume", tag)
        status = _job_change_status(tag, ok, reason, "▶️ Job <code>{tag}</code> resumed.")
        await update.effective_message.reply_text(status, parse_mode=ParseMode.HTML)
        await _reply_jobs_list(iface, update.effective_message)
        return

    # Default: list all jobs
    await _reply_jobs_list(iface, update.effective_message)


@_require_auth
async def cmd_agents(iface: "TelegramInterface", update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    args = ctx.args or []

    # /agents cancel managed  — atomically cancel all on-demand agents
    if len(args) >= 2 and args[0].lower() == "cancel" and args[1].lower() == "managed":
        count = _get_agent_registry().cancel_all_managed()
        if count == 0:
            await update.effective_message.reply_text(
                "ℹ️ No managed sub-agents are currently running.",
                parse_mode=ParseMode.HTML,
            )
        else:
            await update.effective_message.reply_text(
                f"🛑 Cancellation requested for <b>{count}</b> managed sub-agent(s).\n"
                f"Any in-progress LLM calls will be interrupted immediately.",
                parse_mode=ParseMode.HTML,
            )
        return

    # /agents cancel <id>
    if args and args[0].lower() == "cancel":
        agent_id = args[1] if len(args) > 1 else ""
        if not agent_id:
            await update.effective_message.reply_text(
                "Usage: /agents cancel &lt;id&gt;\n"
                "       /agents cancel managed",
                parse_mode=ParseMode.HTML,
            )
            return
        ok = _get_agent_registry().cancel(agent_id)
        if ok:
            await update.effective_message.reply_text(
                f"🛑 Cancellation requested for <code>{html.escape(agent_id)}</code>.\n"
                f"Any in-progress LLM call will be interrupted immediately.",
                parse_mode=ParseMode.HTML,
            )
        else:
            await update.effective_message.reply_text(
                f"❌ No active sub-agent with id <code>{html.escape(agent_id)}</code>.",
                parse_mode=ParseMode.HTML,
            )
        return

    active = _get_agent_registry().list_active()
    if not active:
        await update.effective_message.reply_text(
            "🤖 No sub-agents currently running.\n"
            "<i>Tip: /agents cancel &lt;id&gt; — cancel any visible agent (any source)\n"
            "/agents cancel managed — cancel all capacity-counted agents "
            "(on-demand + scheduled)</i>",
            parse_mode=ParseMode.HTML,
        )
        return

    lines = [f"🤖 <b>Active Sub-Agents</b> ({len(active)})\n"]
    for rec in active:
        tag = f"[{rec.source}]"
        lines.append(f"<code>{html.escape(rec.agent_id)}</code> <b>{html.escape(tag)}</b>")
        lines.append(f"   Model:   <code>{html.escape(rec.model)}</code>")
        lines.append(f"   Task:    {html.escape(rec.task_preview)}{'…' if len(rec.task_preview) >= 80 else ''}")
        lines.append(f"   Started: {rec.elapsed_str()} ago")
        lines.append(f"   Step:    {rec.iteration}")
        if rec.is_cancelled:
            lines.append("   <i>⚠️ Cancellation requested…</i>")
        lines.append("")

    lines.append(
        "<i>Tip: /agents cancel &lt;id&gt; — cancel any visible agent (any source)\n"
        "/agents cancel managed — cancel all capacity-counted agents "
        "(on-demand + scheduled)</i>"
    )
    for chunk in iface._split_message("\n".join(lines)):
        await update.effective_message.reply_text(chunk, parse_mode=ParseMode.HTML)


@_require_auth
async def cmd_tools(iface: "TelegramInterface", update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not iface.tool_registry:
        await update.effective_message.reply_text("Tool registry not available.")
        return

    tools = iface.tool_registry.all()
    if not tools:
        await update.effective_message.reply_text("No tools registered.")
        return

    # All registered tools are MCP tools now (hand-written tools removed)
    mcp_tools = list(tools)

    lines = [f"🔧 <b>Available Tools</b> ({len(tools)} total)\n"]
    if mcp_tools:
        # Group by server
        servers: dict[str, list] = {}
        for t in mcp_tools:
            servers.setdefault(t.server_name, []).append(t)
        lines.append("\n🔌 <b>MCP Tools:</b>")
        for srv_name, srv_tools in servers.items():
            lines.append(f"  <i>{html.escape(srv_name)}</i>")
            for t in srv_tools:
                lines.append(_tool_entry(t))

    for chunk in iface._split_message("\n".join(lines)):
        await update.effective_message.reply_text(chunk, parse_mode=ParseMode.HTML)


@_require_auth
async def cmd_skills(iface: "TelegramInterface", update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not iface.skill_registry:
        await update.effective_message.reply_text("Skills not available.")
        return

    skills = iface.skill_registry.all()
    if not skills:
        await update.effective_message.reply_text("📚 No skills found. Add skill directories under the <code>skills/</code> folder.", parse_mode=ParseMode.HTML)
        return

    lines = [f"📚 <b>Available Skills</b> ({len(skills)} total)\n"]
    for s in skills:
        desc = _truncate_desc(s.description)
        lines.append(f"  • <b>{html.escape(s.name)}</b> — {desc}")
    for chunk in iface._split_message("\n".join(lines)):
        await update.effective_message.reply_text(chunk, parse_mode=ParseMode.HTML)


@_require_auth
async def cmd_reindex(iface: "TelegramInterface", update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not iface._tool_index:
        await update.effective_message.reply_text("⚠️ Tool index not available.")
        return

    status_msg = await update.effective_message.reply_text("⏳ Reindexing tools…")
    loop = asyncio.get_running_loop()
    result = await loop.run_in_executor(None, iface._tool_index.rebuild)

    msg = (
        f"✅ <b>Reindex complete</b>\n"
        f"  Embedded: {result['embedded']}\n"
        f"  Failed: {result['failed']}\n"
        f"  Total: {result['total']}"
    )
    await status_msg.edit_text(msg, parse_mode=ParseMode.HTML)


async def cmd_pair(iface: "TelegramInterface", update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """
    In pairing mode: if the caller is already authorized, generate a
    single-use pairing token. Another user can run /pair <token> to gain access.
    """
    user = update.effective_user
    if user is None:
        logger.debug("Dropping %s update without effective_user", "cmd_pair")
        return
    if iface.security_mode != "pairing":
        await update.effective_message.reply_text("Pairing mode is not enabled.")
        return

    args = ctx.args or []

    if args:
        # Someone submitting a token
        token = args[0].strip()
        pending = iface._pending_pairs.pop(token, None)
        if pending is not None:
            issuer_id, expires_at = pending
        else:
            issuer_id, expires_at = None, 0.0
        if (
            issuer_id is not None
            and time.monotonic() < expires_at
            and iface._is_authorized(issuer_id)
        ):
            iface.allowed_ids.add(user.id)
            logger.info("User %d authorized via pairing token", user.id)
            await update.effective_message.reply_text("✅ Pairing successful! You can now use the agent.")
        else:
            await update.effective_message.reply_text("❌ Invalid or expired pairing token.")
        return

    # Generate a new token (only for already-authorized users)
    if not iface._is_authorized(user.id):
        await iface._send_unauthorized(update)
        return

    token = secrets.token_hex(8)
    expires_at = time.monotonic() + iface._pairing_timeout
    iface._pending_pairs[token] = (user.id, expires_at)
    logger.info("Pairing token generated by user %d", user.id)
    await update.effective_message.reply_text(
        f"🔑 Pairing token (expires in {iface._pairing_timeout:g} seconds):\n<code>{html.escape(token)}</code>\n\n"
        "Share this with the user who should gain access. "
        "They should run: <code>/pair &lt;token&gt;</code>",
        parse_mode=ParseMode.HTML,
    )


@_require_auth
async def cmd_unpair(iface: "TelegramInterface", update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    args = ctx.args or []
    if not args:
        await update.effective_message.reply_text("Usage: /unpair <user_id>")
        return
    try:
        target = int(args[0])
    except ValueError:
        await update.effective_message.reply_text("Invalid user ID.")
        return
    iface.allowed_ids.discard(target)
    iface._pending_pairs = {
        token: pending
        for token, pending in iface._pending_pairs.items()
        if pending[0] != target
    }
    await update.effective_message.reply_text(f"User {target} removed from allowed list.")


async def cmd_myid(iface: "TelegramInterface", update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if user is None:
        logger.debug("Dropping %s update without effective_user", "cmd_myid")
        return
    uid = user.id
    await update.effective_message.reply_text(f"Your Telegram user ID: <code>{uid}</code>", parse_mode=ParseMode.HTML)


@_require_auth
async def cmd_show_ctx(iface: "TelegramInterface", update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Hidden command: send the current LLM system prompt as a file attachment."""
    if not iface.agent:
        await update.effective_message.reply_text("Agent not available.")
        return
    try:
        prompt, tokens = iface.agent.build_system_prompt()
    except Exception as exc:
        _log_ui_failure("System prompt could not be built for /show_ctx", exc)
        await update.effective_message.reply_text(f"Error building context: {exc}")
        return
    buf = io.BytesIO(prompt.encode("utf-8"))
    buf.name = "context.md"
    await update.effective_message.reply_document(
        document=buf,
        filename="context.md",
        caption=f"📋 Current agent context (~{tokens:,} tokens)",
    )


@_require_auth
async def cmd_show_env(iface: "TelegramInterface", update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Hidden command: show the shell environment available to the agent."""
    env = os.environ
    lines = ["<b>🌐 Shell Environment</b>\n"]

    # PATH — one entry per line
    path_val = env.get("PATH", "")
    if path_val:
        lines.append("<b>PATH:</b>")
        for entry in path_val.split(os.pathsep):
            lines.append(f"  {html.escape(entry)}")
        lines.append("")

    # All other variables (sorted, secrets redacted)
    lines.append("<b>Environment variables:</b>")
    for key in sorted(env.keys()):
        if key == "PATH":
            continue
        val = _redact_env_var(key, env[key])
        lines.append(f"  <code>{html.escape(key)}</code> = {html.escape(val)}")

    # Agent-configured paths
    paths_cfg = iface._config.get("paths", {})
    if paths_cfg:
        lines.append("\n<b>Agent paths (from config):</b>")
        for k, v in paths_cfg.items():
            lines.append(f"  <code>{html.escape(k)}</code> = {html.escape(str(v))}")

    text = "\n".join(lines)
    # Telegram max message length is 4096; split if needed
    chunk_size = 4096
    for i in range(0, len(text), chunk_size):
        await update.effective_message.reply_text(text[i:i + chunk_size], parse_mode=ParseMode.HTML)


@_require_auth
async def cmd_memory(iface: "TelegramInterface", update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Hidden command: show graph memory diagnostics (counts, writer health, retrieval stats)."""
    _gm_cfg = iface._config.get("graph_memory", {})
    if not _gm_cfg.get("enabled", False):
        await update.effective_message.reply_text(
            "🧠 <b>Graph Memory</b>\n\nDisabled in config (<code>[graph_memory] enabled = false</code>).",
            parse_mode=ParseMode.HTML,
        )
        return

    _gm_store = getattr(iface, "_graph_memory_store", None)
    _gm_writer = getattr(iface, "_graph_memory_writer", None)

    if _gm_store is None:
        await update.effective_message.reply_text(
            "🧠 <b>Graph Memory</b>\n\n🔴 Initialisation failed — check logs for details.",
            parse_mode=ParseMode.HTML,
        )
        return

    loop = asyncio.get_running_loop()
    ss = await loop.run_in_executor(None, _gm_store.get_stats)
    ws = _gm_writer.get_stats() if _gm_writer is not None else {}

    store_section = (
        "<b>📦 Store</b>\n"
        f"  Entities:  <code>{_fmt_stat(ss.get('entity_count', -1))}</code>\n"
        f"  Facts:     <code>{_fmt_stat(ss.get('relation_count', -1))}</code>\n"
        f"  Episodes:  <code>{_fmt_stat(ss.get('episode_count', -1))}</code>\n"
        f"  Latest:    <code>{html.escape(str(ss.get('latest_episode_ts') or 'none'))}</code>\n"
        f"  Vec index: <code>{'ok' if ss.get('vector_index_ok') else 'error'}</code>"
    )
    if ss.get("stats_error"):
        store_section += f"\n  ⚠️ <i>{html.escape(ss['stats_error'])}</i>"

    worker_alive = ws.get("worker_alive", "N/A")
    writer_section = (
        "<b>✍️ Writer</b>\n"
        f"  Worker:           <code>{'alive' if worker_alive is True else ('stopped' if worker_alive is False else 'N/A')}</code>\n"
        f"  Queue depth:      <code>{_fmt_stat(ws.get('queue_depth', 'N/A'))}</code>\n"
        f"  Pending depth:    <code>{_fmt_stat(ws.get('pending_depth', 'N/A'))}</code>\n"
        f"  Enqueued:         <code>{_fmt_stat(ws.get('enqueued', 0))}</code>\n"
        f"  Skipped short:    <code>{_fmt_stat(ws.get('skipped_short', 0))}</code>\n"
        f"  Batches queued:   <code>{_fmt_stat(ws.get('batches_queued', 0))}</code>\n"
        f"  Batches done:     <code>{_fmt_stat(ws.get('batches_processed', 0))}</code>\n"
        f"  Entities stored:  <code>{_fmt_stat(ws.get('entities_extracted', 0))}</code>\n"
        f"  Facts stored:     <code>{_fmt_stat(ws.get('facts_extracted', 0))}</code>\n"
        f"  Episodes stored:  <code>{_fmt_stat(ws.get('episodes_stored', 0))}</code>\n"
        f"  LLM failures:     <code>{_fmt_stat(ws.get('llm_failures', 0))}</code>\n"
        f"  Parse failures:   <code>{_fmt_stat(ws.get('parse_failures', 0))}</code>\n"
        f"  Write failures:   <code>{_fmt_stat(ws.get('write_failures', 0))}</code>"
    )

    retrieval_section = (
        "<b>🔍 Retrieval</b>\n"
        f"  Hits:             <code>{_fmt_stat(ss.get('retrieval_hits', 0))}</code>\n"
        f"  Misses:           <code>{_fmt_stat(ss.get('retrieval_misses', 0))}</code>\n"
        f"  Injections:       <code>{_fmt_stat(ss.get('context_injections', 0))}</code>"
    )

    text = (
        f"🧠 <b>Graph Memory Diagnostics</b>\n\n"
        f"{store_section}\n\n"
        f"{writer_section}\n\n"
        f"{retrieval_section}"
    )
    chunk_size = 4096
    for i in range(0, len(text), chunk_size):
        await update.effective_message.reply_text(text[i:i + chunk_size], parse_mode=ParseMode.HTML)


async def _capture_models_catalog(registry: "ModelRegistry", *, refresh: bool) -> "CatalogSnapshot":
    """Optionally refresh all providers off the event loop, then capture one snapshot.

    Neither failure path ever mutates catalog state or fabricates success:

    - An exception escaping the registry boundary (not one of its own
      whitelisted codes) is logged at a fixed, safe category only — no
      exception message, type, repr, or traceback (``error_type`` is the
      fixed ``catalog_refresh_failed``) — and the last known view is captured with a visible "refresh failed unexpectedly" notice.
    - Each stale provider of a completed refresh is logged once with its
      specific code, HTTP status and cause class (``log_refresh_failures``).
    - A refresh that completed but could not persist
      (``RefreshReport.persisted is False``) is captured with a distinct
      "not persisted" notice. Both cases capture the registry's current,
      unchanged `CatalogView` — never a guessed or re-derived one.
    """
    from model_registry import log_refresh_failures
    from telegram_models_browse import CatalogSnapshot

    refresh_failed = False
    refresh_not_saved = False
    if refresh:
        try:
            report = await asyncio.to_thread(registry.refresh)
        except Exception:
            refresh_failed = True
            # Contract: nothing derived from the exception (not even its class) is logged.
            agent_logging.log_failure(
                __name__,
                "model catalog refresh raised an unexpected error; showing the last known catalog",
                agent_logging.FailureInfo("catalog_refresh_failed", None, ""),
                with_message=False,
            )
        else:
            log_refresh_failures(report, __name__)
            if not report.persisted:
                refresh_not_saved = True
    view = registry.view()
    # The registry's selection notice is a construction-time constant. Once a successful select
    # has replaced the unusable preference the runtime state is saved-and-active (a failed save
    # changes neither), so only then is the notice stale; the cache notice is never gated.
    resolved = view.active_model_id is not None and view.remembered_model_id == view.active_model_id
    return CatalogSnapshot(
        view, refresh_failed=refresh_failed, refresh_not_saved=refresh_not_saved,
        cache_notice=registry.cache_notice,
        selection_notice=None if resolved else registry.selection_notice,
    )


async def _render_models_catalog(registry: "ModelRegistry", *, refresh: bool = True) -> "CatalogRenderResult":
    """Capture (refreshing by default) and render page one of the catalog."""
    return (await _capture_models_catalog(registry, refresh=refresh)).render()


async def _render_models_catalog_text(registry: "ModelRegistry") -> str:
    """Text-only convenience for callers that don't need shown-model ids."""
    return (await _render_models_catalog(registry)).text


def _principal_id(value: object) -> int | None:
    """Return `value` if it is a real Telegram int id, else ``None``."""
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return None


def _models_catalog_keyboard(
    iface: "TelegramInterface",
    snapshot: "CatalogSnapshot",
    result: "CatalogRenderResult",
    *,
    user_id: object,
    chat_id: object,
    nav_token: str | None = None,
    page: int = 0,
) -> InlineKeyboardMarkup:
    """Build the `/models` keyboard: Refresh, available ``← Previous``/``Next →``
    controls, then one opaque Select control per visible entry, bound to
    `user_id`/`chat_id`.

    Select controls come from the captured snapshot's visible entries, never a
    second registry lookup. Fails closed: without a token cache or a valid
    user and chat id, no Select control is minted for a shared or placeholder
    principal; without browse state no navigation control is offered.
    """
    from telegram_formatter import MODELS_REFRESH_CALLBACK
    from telegram_models_browse import nav_callback

    rows = [[InlineKeyboardButton("🔄 Refresh", callback_data=MODELS_REFRESH_CALLBACK)]]
    if nav_token is not None:
        nav_row = []
        if page > 0:
            nav_row.append(InlineKeyboardButton("← Previous", callback_data=nav_callback(nav_token, page - 1)))
        if result.end < len(snapshot.view.models):
            nav_row.append(InlineKeyboardButton("Next →", callback_data=nav_callback(nav_token, page + 1)))
        if nav_row:
            rows.append(nav_row)
    token_cache = getattr(iface, "model_selection_tokens", None)
    user = _principal_id(user_id)
    chat = _principal_id(chat_id)
    if token_cache is not None and user is not None and chat is not None:
        for record in snapshot.view.models[result.start:result.end]:
            callback_data = token_cache.issue(record.id, user_id=user, chat_id=chat)
            label = f"Select: {record.display_name[:40]}"
            rows.append([InlineKeyboardButton(label, callback_data=callback_data)])
    return InlineKeyboardMarkup(rows)


def _open_catalog_page_one(
    iface: "TelegramInterface", snapshot: "CatalogSnapshot", *, user_id: object, chat_id: object,
) -> tuple["CatalogRenderResult", InlineKeyboardMarkup, str | None]:
    """Render page one with fresh browse state; returns the unbound browse token too."""
    from telegram_models_browse import browse_store

    result = snapshot.render()
    user = _principal_id(user_id)
    chat = _principal_id(chat_id)
    token = None
    if user is not None and chat is not None:
        token, state = browse_store(iface).open(snapshot, user_id=user, chat_id=chat)
        state.record_page(0, result)
    keyboard = _models_catalog_keyboard(iface, snapshot, result, user_id=user_id, chat_id=chat_id, nav_token=token)
    return result, keyboard, token


@_require_auth
async def cmd_models(iface: "TelegramInterface", update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Show the cached provider model catalog with refresh and opaque selection buttons.

    The exact ``refresh`` argument forces a refresh of every configured
    provider, bypassing the automatic-attempt cooldown. Otherwise providers
    are refreshed first only when the cached view needs it (empty inventory,
    or a provider without a recent UTC last success) and the cooldown allows
    it. Any other argument opens the catalog like plain `/models`.
    """
    from telegram_models_browse import browse_store, needs_automatic_refresh, refresh_gate, utc_now

    registry = iface.model_registry
    now = getattr(iface, "models_utc_now", utc_now)()
    forced = list(getattr(ctx, "args", None) or []) == ["refresh"]
    # The gate is reserved synchronously, before the first await, so
    # overlapping opens cannot both start an automatic attempt.
    refresh = forced or (needs_automatic_refresh(registry.view(), now) and refresh_gate(iface).try_reserve())
    snapshot = await _capture_models_catalog(registry, refresh=refresh)
    result, keyboard, token = _open_catalog_page_one(
        iface, snapshot,
        user_id=getattr(getattr(update, "effective_user", None), "id", None),
        chat_id=getattr(getattr(update, "effective_chat", None), "id", None),
    )
    sent = await update.effective_message.reply_text(result.text, parse_mode=ParseMode.HTML, reply_markup=keyboard)
    message_id = _principal_id(getattr(sent, "message_id", None))
    if token is not None and message_id is not None:
        browse_store(iface).bind(token, message_id)


def _effort_remainder(message: Any) -> str:
    """Return the verbatim text after ``/effort[@bot]`` and exactly one separator.

    The command token's length comes from its leading ``bot_command`` entity
    (falling back to the first whitespace), so a ``@bot`` suffix is honoured.
    Exactly one separator character is removed; the rest — including leading,
    trailing or internal whitespace of an advertised name — is kept as-is.
    """
    text = getattr(message, "text", None) or ""
    length = next(
        (
            entity.length
            for entity in (getattr(message, "entities", None) or ())
            if entity.type == "bot_command" and entity.offset == 0
        ),
        None,
    )
    if length is None:
        match = _re.match(r"\S*", text)
        length = match.end() if match else 0
    return text[length + 1:]


_EFFORT_SELECTION_CHANGED = "❌ The active model changed. Send /effort again to see current choices."
_EFFORT_SAVE_FAILED = "❌ Could not save your effort choice. Nothing changed — try again."
_EFFORT_NO_MODEL = "❌ No model is selected. Use /models to select a model, then send /effort again."


#: Most choice buttons one `/effort` keyboard renders; the rest stay typed-only.
_EFFORT_MAX_BUTTONS = 8


def _effort_keyboard(
    iface: "TelegramInterface", state: "EffortState", *, user_id: object, chat_id: object
) -> InlineKeyboardMarkup | None:
    """Build one opaque, owner/revision-bound button per choice, default first.

    Fails closed (``None``) without a token cache or a real user and chat id.
    Never mints more tokens than the cache retains, so a keyboard cannot
    evict its own earlier buttons (``default`` is always first and kept).
    """
    from telegram_formatter import effort_button_label

    tokens = getattr(iface, "effort_tokens", None)
    user = _principal_id(user_id)
    chat = _principal_id(chat_id)
    if tokens is None or user is None or chat is None:
        return None
    keys = list(state.choices)[: min(_EFFORT_MAX_BUTTONS, tokens.capacity)]
    rows = [
        [InlineKeyboardButton(
            effort_button_label(key),
            callback_data=tokens.issue(state.selector, state.selection_revision, key, user_id=user, chat_id=chat),
        )]
        for key in keys
    ]
    return InlineKeyboardMarkup(rows) if rows else None


@_require_auth
async def cmd_effort(iface: "TelegramInterface", update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Show the active model's effort state, or save one typed rendered choice.

    The durable save runs in a worker thread (never on the event loop). Known
    registry outcomes get their fixed copy; any other ordinary failure has an
    unknown outcome and gets the fixed "could not confirm" reply without
    exception detail. Cancellation propagates.
    """
    registry = iface.model_registry
    view = registry.view()
    message = update.effective_message
    if view.active_model_id is None:
        await message.reply_text(_EFFORT_NO_MODEL)
        return
    from model_registry import ModelRegistryError
    from telegram_callbacks import _EFFORT_UNKNOWN_TEXT
    from telegram_formatter import render_effort_rejected, render_effort_saved, render_effort_state

    choice = _effort_remainder(message)
    if choice:
        try:
            result = await asyncio.to_thread(
                registry.set_effort,
                view.active_model_id, choice, expected_selection_revision=view.selection_revision,
            )
        except ModelRegistryError as exc:
            if exc.code == "unsupported_effort":
                text = render_effort_rejected(choice, registry.effort_state(view.active_model_id))
            elif exc.code == "selection_changed":
                text = _EFFORT_SELECTION_CHANGED
            elif exc.code == "persistence_failed":
                text = _EFFORT_SAVE_FAILED
            else:
                _log_class_only("effort selection failed unexpectedly", exc)
                text = _EFFORT_UNKNOWN_TEXT
        except Exception as exc:  # contain any ordinary failure; the outcome is unknown
            _log_class_only("effort selection failed unexpectedly", exc)
            text = _EFFORT_UNKNOWN_TEXT
        else:
            text = render_effort_saved(view.active_model_id, choice, recovered=result.status == "recovered")
        await message.reply_text(text, parse_mode=ParseMode.HTML)
        return
    state = registry.effort_state(view.active_model_id)
    text = render_effort_state(state, snapshot_available=registry.public_snapshot() is not None)
    keyboard = _effort_keyboard(
        iface, state,
        user_id=getattr(getattr(update, "effective_user", None), "id", None),
        chat_id=getattr(getattr(update, "effective_chat", None), "id", None),
    )
    await message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=keyboard)

