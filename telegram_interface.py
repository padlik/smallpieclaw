"""
telegram_interface.py
---------------------
Telegram bot interface with two security modes:
  - allowlist: only pre-configured user IDs may interact
  - pairing:   users request access; owner approves via /pair command
"""

from __future__ import annotations

import asyncio
import agent_logging
import base64
import contextlib
import dataclasses
import enum
import html
import logging
import os
import re
import secrets
import threading
import time
from collections import deque
from dataclasses import dataclass
from functools import partial
from concurrent.futures import Future, InvalidStateError
from typing import AsyncIterator, Callable, Coroutine, Optional, Protocol

import httpx

from daemon_shutdown import UNCONFIRMED_ERROR, DrainUnconfirmedError, ShutdownRequest
from model_registry import ModelRegistryError
from trace_context import new_trace_id
from turn_completion import await_to_completion

from telegram import BotCommand, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ChatAction, ParseMode
from telegram.ext import (
    Application,
    ApplicationHandlerStop,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    TypeHandler,
    filters,
)

from telegram_formatter import (
    ResultNotice,
    details_callback_data,
    ensure_notice_fits,
    format_startup_digest,
    split_message as _split_message_impl,
    format_jobs_list as _format_jobs_list_impl,
    md_to_html as _md_to_html,
)
from telegram_commands import (
    cmd_start, cmd_help, cmd_status, cmd_stop, cmd_reset, cmd_compress,
    cmd_verbose, cmd_jobs, cmd_agents, cmd_prompts, cmd_tools, cmd_skills,
    cmd_reindex, cmd_pair, cmd_unpair, cmd_myid,
    cmd_show_ctx, cmd_show_env, cmd_memory, cmd_models, cmd_effort, cmd_mode,
    cmd_resume, cmd_context, RESUME_BUSY_TEXT,
)
from telegram_mcp_commands import cmd_mcp
from telegram_callbacks import (
    cb_confirm, cb_effort_select, cb_model_select, cb_model_switch, cb_models_nav, cb_models_refresh, cb_mode_switch,
    cb_deferred, cb_subagent_confirm,
    cb_oauth_cancel, cb_llm_retry, cb_job_details,
)

logger = logging.getLogger(__name__)


def _log_ui_failure(
    msg: str, exc: BaseException, *, level: int = logging.WARNING, **fields: object
) -> None:
    """Record a handled Telegram failure with ``error_type``/``err`` as fields (design D8)."""
    agent_logging.log_failure(
        __name__, msg, agent_logging.classify_failure(exc), level=level, **fields
    )


def _task_text_with_artifact(
    caption: str, filename: str, dest: str, size_str: str
) -> str:
    """Build an agent task text that includes the caption plus artifact metadata.

    Args:
        caption: The message caption supplied by the user.
        filename: The original filename of the uploaded file.
        dest: The absolute path where the file was saved.
        size_str: Human-readable file size string (e.g. "512.0 KB").

    Returns:
        A string with the caption followed by a structured artifact section.
    """
    return (
        f"{caption}\n\n"
        f"Uploaded artifact:\n"
        f"- name: {filename}\n"
        f"- path: {dest}\n"
        f"- size: {size_str}"
    )


# Name python-telegram-bot gives its updater polling task; watched so an
# unexpected polling exit converges on the same graceful drain.
_PTB_POLLING_TASK_NAME = "Updater:start_polling:polling_task"

# Callback answers that only resolve already-admitted work stay accepted
# while quiescing; every other update is refused once a stop is requested.
_DRAIN_ACCEPTED_CALLBACKS = ("confirm_", "subconfirm_")

# Transport states: sends are accepted only while OPEN.
_TRANSPORT_NEW = "new"
_TRANSPORT_OPEN = "open"
_TRANSPORT_CLOSED = "closed"

# Result of a root turn whose worker starts after a stop request.
_CANCELLED_RESULT = "[Cancelled]"
_SHUTTING_DOWN_TEXT = "🛑 The agent is shutting down; this request was not started."


class DrainHooks(Protocol):
    """Daemon owner drain driven by the Telegram lifecycle."""

    def close_admission(self) -> None:
        """Close every owner's admission (non-blocking, idempotent)."""

    def begin_cancellation(self) -> bool:
        """Start owner cancellation off the calling thread; False if it could not start."""

    def wait_drained(self) -> None:
        """Block until all owners' work has finished; raise DrainUnconfirmedError if unproven."""


def _stop_requested(iface: object) -> bool:
    """True once *iface*'s daemon stop request has been made."""
    shutdown = getattr(iface, "_shutdown", None)
    return isinstance(shutdown, ShutdownRequest) and shutdown.requested


def _classify_final_status(result: str) -> str:
    """Map a react_loop result string to a PromptRegistry status."""
    if result.startswith("❌"):
        return "failed"
    if result == "[Cancelled]":
        return "cancelled"
    return "done"


@dataclasses.dataclass
class _DeferredMessage:
    """A message that arrived while the agent was busy — held for operator decision."""

    task_text: str
    images: list[str]
    # Keep a reference to the Telegram message that was deferred so we can
    # reply to it when the operator decides to run or discard it.
    source_message: object  # telegram.Message
    # Owner of this deferred message (original sender's Telegram user id).
    user_id: int
    # Unique token embedded in callback_data so each Run/Discard button
    # targets exactly this deferred entry — prevents an old button from
    # accidentally running a newer deferred item that replaced this one.
    token: str


class StepTag(enum.Enum):
    """Tag classifying a panel step for merge/patch logic."""

    THINKING = "THINKING"
    TOOL_RUNNING = "TOOL_RUNNING"
    # None is used for untagged result/fallback steps.


@dataclass
class Step:
    """A single panel step: timestamp, rendered HTML, and classification tag."""

    elapsed: float
    html: str
    tag: StepTag | None = None


class _ProgressPanel:
    """Scrolling step-log panel for a single agent run.

    Owns step accumulation, message classification, edit throttling and the
    progress callback used by the agent runtime for one ``_complete_turn``.
    """

    _MIN_EDIT_INTERVAL: float = 1.5
    _MAX_STEPS: int = 5

    def __init__(
        self,
        interface: "TelegramInterface",
        status_message: object,
        loop: asyncio.AbstractEventLoop,
        update: Update,
        ctx: ContextTypes.DEFAULT_TYPE,
    ) -> None:
        """Initialize panel state for one agent run.

        Args:
            interface: The ``TelegramInterface`` instance that owns this run.
            status_message: The ``telegram.Message`` used as the live panel.
            loop: The running asyncio event loop (used to schedule Telegram edits
                safely from the synchronous progress callback).
            update: The current PTB ``Update``.
            ctx: The current PTB ``ContextTypes.DEFAULT_TYPE``.
        """
        self._interface = interface
        self._status_message = status_message
        self._loop = loop
        self._update = update
        self._ctx = ctx
        self._chat_id = update.effective_chat.id
        self._steps: list[Step] = []
        self._task_start = time.monotonic()
        self._last_edit_ts: float = 0.0
        self._step_n: int = 0
        self._drain_status: Step | None = None
        self._progress_dispatch: dict[str, Callable[[str], None]] = {
            "__CONFIRM__:": self._handle_confirm_progress,
            "__FILE__": self._handle_file_progress,
            "__TOOL_END__:": self._handle_tool_end_progress,
            "__DRAINING__:": self._handle_drain_progress,
            "__DRAIN_ERROR__:": self._handle_drain_error_progress,
        }

    async def typing_loop(self) -> None:
        """Keep the "typing…" indicator alive while the agent is working."""
        while True:
            try:
                await self._ctx.bot.send_chat_action(
                    chat_id=self._chat_id, action=ChatAction.TYPING
                )
            except Exception as exc:  # noqa: BLE001 - best-effort Telegram call
                _log_ui_failure("Typing indicator send failed", exc, level=logging.DEBUG)
            await asyncio.sleep(4)

    def classify(self, msg: str) -> tuple[str, StepTag | None]:
        """Return a single-line HTML snippet for a progress message plus a tag.

        Returns:
            A 2-tuple of (html_text, tag).  The tag classifies the step for
            panel management (e.g. ``StepTag.THINKING``, ``StepTag.TOOL_RUNNING``)
            and may be ``None`` for result/fallback lines.
        """
        from react_loop import _tool_icon  # local import to avoid circular at module level

        if msg.startswith("Resuming with "):
            # Model-handoff notice: checked before the content classifiers below so a
            # model ID containing e.g. "Thinking" cannot mask the provider-handoff
            # sentence; shown whole, neutral tag, no step increment.
            return html.escape(msg.split("\n")[0]), None
        if "Thinking" in msg or msg.startswith("⚙️"):
            self._step_n += 1
            return "⚙️ <i>Thinking…</i>", StepTag.THINKING
        if "Running tool:" in msg:
            # e.g. "🖥️ Running tool: `shell`\nshell \"python3 -c ...\""
            name = msg.split("`")[1] if "`" in msg else msg.split(":")[-1].strip()
            icon = _tool_icon(name.strip())
            brief = msg.split("\n", 1)[1] if "\n" in msg else ""
            brief_html = html.escape(brief.strip()) if brief.strip() else ""
            return (
                f"{icon} Running: <code>{html.escape(name.strip())}</code>"
                f"{(' ' + brief_html) if brief_html else ''}"
            ), StepTag.TOOL_RUNNING
        # Defensive fallback: TOOL_END normally arrives via the __TOOL_END__
        # prefix handler above. These branches handle the rare case where a
        # result-formatted message reaches classify() directly (e.g. legacy
        # callers, test harnesses). They are not on the normal panel path.
        if "✅" in msg and "**" in msg:
            # result line e.g. "🖥️ **shell** ✅\n..."
            first_line = msg.split("\n")[0]
            match = re.search(r"\*\*(.+?)\*\*", first_line)
            if match:
                icon_part = first_line[:first_line.index("**")]
                suffix = first_line[first_line.rindex("**") + 2:]
                return (
                    f"{icon_part}<b>{html.escape(match.group(1))}</b>"
                    f"{html.escape(suffix)}",
                    None,
                )
            return html.escape(first_line), None
        if "❌" in msg and "**" in msg:
            first_line = msg.split("\n")[0]
            match = re.search(r"\*\*(.+?)\*\*", first_line)
            if match:
                icon_part = first_line[:first_line.index("**")]
                suffix = first_line[first_line.rindex("**") + 2:]
                return (
                    f"{icon_part}<b>{html.escape(match.group(1))}</b>"
                    f"{html.escape(suffix)}",
                    None,
                )
            return html.escape(first_line), None
        # Fallback: plain first line, truncated
        first_line = msg.split("\n")[0][:80]
        return html.escape(first_line), None

    def build_panel(self) -> str:
        """Render the current panel HTML from the accumulated step log."""
        elapsed = time.monotonic() - self._task_start
        mins, secs = divmod(int(elapsed), 60)
        time_str = f"{mins}m {secs}s" if mins else f"{secs}s"
        header = (
            f"⚡ <b>Agent working</b>  •  Step {self._step_n}  •  {time_str}\n\n"
        )
        visible = self._steps[-self._MAX_STEPS:]
        lines: list[str] = []
        for step in visible:
            sm, ss = divmod(int(step.elapsed), 60)
            ts = f"{sm}:{ss:02d}" if sm else f"0:{ss:02d}"
            lines.append(f"<code>[{ts}]</code> {step.html}")
        if self._drain_status is not None:
            step = self._drain_status
            sm, ss = divmod(int(step.elapsed), 60)
            ts = f"{sm}:{ss:02d}" if sm else f"0:{ss:02d}"
            lines.append(f"<code>[{ts}]</code> {step.html}")
        return header + "\n".join(lines)

    def flush_panel(self, force: bool = False) -> None:
        """Throttle-edit the status message with the current panel HTML.

        Args:
            force: When ``True``, bypass the minimum edit interval throttle.
        """
        now = time.monotonic()
        if not force and now - self._last_edit_ts < self._MIN_EDIT_INTERVAL:
            return
        self._last_edit_ts = now
        self._interface._submit_send(self._interface._safe_edit_html(
                self._status_message, self.build_panel()
            ))

    def milestone_notify(self, step: int) -> None:
        """Send a non-blocking Telegram milestone notification.

        Dispatched from the react loop worker thread as a tracked Telegram
        send (see ``TelegramInterface._submit_send``); the agent never waits
        for delivery.
        """
        loop = self._loop
        if loop is None or not loop.is_running():
            return

        chat_id = self._chat_id

        async def _send() -> None:
            try:
                await self._ctx.bot.send_message(
                    chat_id=chat_id,
                    text=f"🐾 Step {step} — still running…",
                    parse_mode=ParseMode.HTML,
                )
            except Exception as exc:  # noqa: BLE001 - best-effort Telegram call
                _log_ui_failure("Step milestone message send failed", exc, level=logging.DEBUG)

        try:
            self._interface._submit_send(_send())
        except Exception as exc:  # noqa: BLE001 - best-effort Telegram call
            _log_ui_failure("Step milestone submission failed", exc, level=logging.DEBUG)

    def _handle_confirm_progress(self, msg: str) -> None:
        """Handle ``__CONFIRM__:{token}:{tool_name}:{description}`` signals."""
        # Format: __CONFIRM__:{token}:{tool_name}:{description}
        parts = msg.split(":", 3)
        token = parts[1]
        tool_name = parts[2] if len(parts) > 2 else ""
        description = parts[3] if len(parts) > 3 else tool_name
        builtin = getattr(
            getattr(self._interface, "agent", None), "builtin_executor", None
        )
        zone_path = builtin._zone_paths.get(token, "") if builtin is not None else ""
        self._interface._submit_send(
            self._interface._send_confirmation_prompt(
                self._update.effective_message,
                token,
                tool_name,
                description,
                zone_path=zone_path,
            )
        )

    def _handle_file_progress(self, msg: str) -> None:
        """Handle ``__FILE__:{path_b64}:{caption_b64}`` signals."""
        _, path_b64, caption_b64 = msg.split(":", 2)
        try:
            file_path = base64.b64decode(path_b64).decode()
            caption = base64.b64decode(caption_b64).decode()
        except Exception as exc:  # noqa: BLE001 - best-effort Telegram call
            _log_ui_failure("File progress signal could not be decoded", exc, level=logging.DEBUG)
            file_path, caption = "", ""
        if file_path:
            self._interface._submit_send(self._interface._send_file_to_chat(
                    self._update.effective_message, file_path, caption
                ))

    def _handle_tool_end_progress(self, msg: str) -> None:
        """Handle ``__TOOL_END__:{ok|fail}:{tool_name}`` signals."""
        rest = msg[len("__TOOL_END__:"):]
        status, _, remainder = rest.partition(":")
        tool_name, _, verbose_payload = remainder.partition("\n")
        success = status == "ok"
        if tool_name == "skill_load":
            self._finish_skill_load_step(success, verbose_payload)
            return
        # Find last TOOL_RUNNING step and merge ✅/❌ in place
        for i in reversed(range(len(self._steps))):
            if self._steps[i].tag == StepTag.TOOL_RUNNING:
                step = self._steps[i]
                base = re.sub(r"\s*<i>.*?</i>\s*$", "", step.html, flags=re.DOTALL)
                marker = " ✅" if success else " ❌"
                step.html = f"{base}{marker}"
                break
        else:
            # Fallback: no TOOL_RUNNING step — append a new result step
            from react_loop import _tool_icon
            icon = _tool_icon(tool_name)
            marker = "✅" if success else "❌"
            elapsed = time.monotonic() - self._task_start
            self._steps.append(
                Step(elapsed, f"{icon} <b>{html.escape(tool_name)}</b> {marker}", None)
            )
        # If verbose, send the verbose payload as a separate event
        if self._interface._verbose and verbose_payload:
            self._interface._submit_send(self._interface._send_verbose_event(
                    self._ctx.bot, self._chat_id, verbose_payload
                ))
        self.flush_panel()

    def _finish_skill_load_step(self, success: bool, label: str) -> None:
        """Show a skill_load result as its plain-text label, escaped literally.

        *label* comes from ``fmt_tool_result_progress`` (a FULL/SHORT label with
        the registry ID, or the fixed failure text). It replaces the running
        line, which is then untagged so it is final, and, in verbose mode, is
        sent once as escaped HTML without Markdown parsing.
        """
        from react_loop import _tool_icon
        from tool_formatting import SKILL_ACTIVE_PREFIX, SKILL_LOADED_PREFIX, SKILL_NOT_LOADED_TEXT
        # One classification drives both marker and label: only an ok status
        # with a FULL/SHORT label is a verified success; anything else is shown
        # as the fixed failure (the execution outcome itself is untouched).
        verified = success and label.startswith((SKILL_LOADED_PREFIX, SKILL_ACTIVE_PREFIX))
        if not verified:
            label = SKILL_NOT_LOADED_TEXT
        marker = "✅" if verified else "❌"
        step_html = f"{_tool_icon('skill_load')} {html.escape(label)} {marker}"
        for step in reversed(self._steps):
            if step.tag == StepTag.TOOL_RUNNING:
                step.html = step_html
                step.tag = None  # completed: later tool ends must not merge into it
                break
        else:
            elapsed = time.monotonic() - self._task_start
            self._steps.append(Step(elapsed, step_html, None))
        if self._interface._verbose:
            self._interface._submit_send(self._interface._send_verbose_event(
                self._ctx.bot, self._chat_id, label, literal=True,
            ))
        self.flush_panel()

    def _handle_drain_progress(self, msg: str) -> None:
        """Show a persistent operator-facing status while child cleanup runs."""
        del msg  # Agent IDs are internal and intentionally not shown in Telegram.
        elapsed = time.monotonic() - self._task_start
        self._drain_status = Step(
            elapsed, "⏳ <i>Stopping sub-agents…</i>", None
        )
        self.flush_panel(force=True)

    def _handle_drain_error_progress(self, msg: str) -> None:
        """Replace the drain status with a safe cleanup-failure summary."""
        del msg  # Exception details are internal and may contain sensitive data.
        elapsed = time.monotonic() - self._task_start
        self._drain_status = Step(
            elapsed,
            "⚠️ <i>Sub-agent cleanup failed; the run may still be draining.</i>",
            None,
        )
        self.flush_panel(force=True)

    def _handle_verbose_event(self, msg: str) -> None:
        """Forward verbose progress prefixes as separate events."""
        self._interface._submit_send(self._interface._send_verbose_event(
                self._ctx.bot, self._chat_id, msg
            ))

    def _handle_normal_progress(self, msg: str) -> None:
        """Append a regular progress message to the step log and flush."""
        elapsed = time.monotonic() - self._task_start
        html_text, tag = self.classify(msg)
        # Thinking-duration retroactive patch: if the last step is THINKING,
        # compute duration and patch its HTML in place.
        if self._steps and self._steps[-1].tag == StepTag.THINKING:
            step = self._steps[-1]
            duration = elapsed - step.elapsed
            step.html = step.html.replace("Thinking…", f"Thinking… {int(duration)}s")
        self._steps.append(Step(elapsed, html_text, tag))
        self.flush_panel()

    def dispatch_progress(self, msg: str) -> None:
        """Progress callback passed to the agent runtime.

        Routes the message by prefix to a dedicated handler method;
        verbose-event prefixes and normal progress are handled as fallbacks.
        """
        for prefix, handler in self._progress_dispatch.items():
            if msg.startswith(prefix):
                handler(msg)
                return
        if self._interface._verbose and any(
            msg.startswith(prefix) for prefix in _VERBOSE_EVENT_PREFIXES
        ):
            self._handle_verbose_event(msg)
            return
        self._handle_normal_progress(msg)


# Upper bound on how long post-initialisation waits for the startup notice
# flush before startup completes anyway (the flush is not cancelled).
_STARTUP_NOTICE_FLUSH_TIMEOUT_S = 30.0


class TelegramInterface:
    """
    Wraps python-telegram-bot and enforces access control.
    Calls `agent_handler(user_id, text, reply_fn)` for each authorized message.
    """

    def __init__(
        self,
        config: dict,
        agent_handler: Callable,
        agent_reset_fn: Optional[Callable] = None,
        agent_compress_fn: Optional[Callable] = None,
        scheduler=None,
        tool_registry=None,
        llm_client=None,
        tool_index=None,
        skill_registry=None,
        usage_registry=None,
        downloads_dir: str = "downloads",
        mcp_manager=None,             # Optional[MCPManager]
        *,
        model_registry,               # ModelRegistry — required: /models is registry-only
        model_selection_tokens=None,  # Optional[SelectionTokenCache] — /models selection (task 8.2)
        shutdown: Optional[ShutdownRequest] = None,
    ):
        tg_cfg = config["telegram"]
        # Daemon stop request; a standalone interface gets its own.
        self._shutdown = shutdown if shutdown is not None else ShutdownRequest()
        self._transport_state = _TRANSPORT_NEW
        self._transport_lock = threading.Lock()
        # Accepted sends counted until their loop task (including cleanup) ends.
        self._accepted_sends = 0
        self._send_tasks: set[asyncio.Task] = set()
        self._sends_changed: Optional[asyncio.Event] = None
        # Update-processing tasks admitted by the gate: the handler barrier.
        self._update_tasks: set[asyncio.Task] = set()
        self._config = config
        self.token: str = tg_cfg["bot_token"]
        self.security_mode: str = tg_cfg.get("security_mode", "allowlist")
        self._pairing_timeout: float = float(tg_cfg.get("pairing_timeout", 300))
        self.allowed_ids: set[int] = {int(uid) for uid in tg_cfg.get("allowed_user_ids", [])}
        self.agent_handler = agent_handler
        self.agent_reset_fn = agent_reset_fn
        self.agent_compress_fn = agent_compress_fn
        self.agent = None  # Set by main.py for resume() support
        self.scheduler = scheduler
        self.tool_registry = tool_registry
        self.llm_client = llm_client
        self._tool_index = tool_index
        self.skill_registry = skill_registry
        self._usage_registry = usage_registry  # TokenUsageRegistry
        self.mcp_manager = mcp_manager
        self.model_registry = model_registry
        if model_selection_tokens is None:
            from telegram_model_selection import SelectionTokenCache

            model_selection_tokens = SelectionTokenCache()
        self.model_selection_tokens = model_selection_tokens  # SelectionTokenCache — /models selection (task 8.2)
        from telegram_effort_tokens import EffortTokenCache

        self.effort_tokens = EffortTokenCache()  # /effort keyboard callbacks (task 5.2)
        from telegram_models_browse import AutomaticRefreshGate

        self.models_refresh_gate = AutomaticRefreshGate()  # /models automatic-refresh cooldown
        from telegram_models_browse import BrowseStore

        self.models_browse = BrowseStore()  # /models per-message browse state
        from telegram_models_browse import MessageCoordinator

        self.models_message_gates = MessageCoordinator()  # /models same-message edit ordering
        self._downloads_dir = os.path.abspath(downloads_dir)
        self._prompt_registry = None  # Optional[PromptRegistry] — wired by main.py
        self._start_time = time.time()

        # Pairing state: {token: (issuer_user_id, monotonic_expiry)}
        self._pending_pairs: dict[str, tuple[int, float]] = {}

        # One interactive session gate shared by every authorized alias: at
        # most one operator turn, /reset or /compress runs at a time.  /stop,
        # confirmation callbacks and scheduled runs never take it.  A message
        # arriving while it is held is deferred per sender (replacing that
        # sender's earlier pending item) and offered Run / Discard afterwards.
        self._session_gate = asyncio.Lock()
        # Deferred messages are keyed by a per-message token (not user_id) so
        # that each Run/Discard button targets exactly the entry it was created
        # for — an old button cannot accidentally run a newer deferred item.
        self._deferred_messages: dict[str, _DeferredMessage] = {}
        # Maps user_id → token of that sender's latest *unredeemed* deferred
        # item.  Cleared only by Run/Discard naming that token, or replaced
        # (invalidating the older payload) by a newer deferral.
        self._current_deferred_token: dict[int, str] = {}
        # Tokens whose Run/Discard offer has not been sent yet.  Detached
        # synchronously when the session is released and delivered outside it.
        self._pending_offers: list[str] = []

        # Verbose mode: send each agent action as a new message instead of editing
        self._verbose: bool = False

        self._app: Optional[Application] = None
        # Saved when run() starts — used by send_message_to_users() from threads
        self._loop: Optional[asyncio.AbstractEventLoop] = None

        # Scheduled run-result notices wait here, in memory only, until no
        # operator turn is active.  Delivery is best-effort: a restart drops the
        # queue and retained job history stays authoritative.  The gate
        # serializes the idle check + send against new turn admission.
        self._notice_queue: deque[ResultNotice] = deque()
        self._notice_gate = asyncio.Lock()
        self._active_turns = 0
        self._flush_tasks: set[asyncio.Task] = set()
        if scheduler is not None:
            scheduler.set_result_notice_sink(self.enqueue_scheduled_notice)

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def build(self) -> Application:
        self._app = (
            Application.builder()
            .token(self.token)
            .concurrent_updates(True)  # allow callback queries while agent is running
            .post_init(self._post_init)
            .build()
        )
        self._register_handlers()
        # Admission gate ahead of every handler group (see _refuse_after_stop).
        self._app.add_handler(TypeHandler(object, self._refuse_after_stop), group=-1)
        logger.info(
            "Telegram bot built. Security mode: %s. Allowed IDs: %s",
            self.security_mode,
            self.allowed_ids or "(any via pairing)",
        )
        return self._app

    def send_oauth_prompt(
        self, chat_id: int, server_name: str, auth_url: str, timeout: int = 300
    ) -> Optional[Future]:
        """Send an OAuth authorize/cancel prompt to the operator.

        Thread-safe — marshals onto the Telegram event loop via
        a tracked transport send.  Safe to call from the MCP event loop
        thread or any other thread.

        Args:
            chat_id: Telegram chat ID to send the prompt to.
            server_name: Human-readable MCP server name for the prompt text.
            auth_url: Full OAuth authorization URL for the Authorize button.
            timeout: OAuth flow timeout in seconds, surfaced in the prompt text.

        Returns:
            A ``concurrent.futures.Future`` representing the in-flight
            send_message call, or ``None`` if the prompt could not be
            scheduled (app not built or loop not running).
        """
        from telegram import InlineKeyboardButton, InlineKeyboardMarkup

        if not self._app:
            logger.warning(
                "send_oauth_prompt: Telegram app not built; cannot send "
                "auth URL for MCP [%s]: %s",
                server_name,
                auth_url,
            )
            return None

        timeout_str = f"{timeout // 60} min" if timeout >= 60 else f"{timeout} sec"

        markup = InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("Authorize", url=auth_url)],
                [InlineKeyboardButton("Cancel", callback_data="oauth_cancel:")],
            ]
        )

        async def _send() -> None:
            try:
                await self._app.bot.send_message(
                    chat_id=chat_id,
                    text=(
                        f"🔐 MCP server '{html.escape(server_name)}' requires "
                        f"authorization.\n"
                        f"Tap <b>Authorize</b> below — waiting up to {timeout_str}:"
                    ),
                    reply_markup=markup,
                    parse_mode=ParseMode.HTML,
                )
                logger.info(
                    "OAuth prompt delivered to chat %s (MCP [%s])",
                    chat_id,
                    server_name,
                )
            except Exception as exc:  # noqa: BLE001
                _log_ui_failure(
                    "Failed to send OAuth prompt",
                    exc,
                    level=logging.WARNING,
                    server=server_name,
                    chat_id=chat_id,
                )
                raise

        future = self._submit_send(_send())
        if future is not None:
            return future
        else:
            logger.warning(
                "send_oauth_prompt: Telegram transport unavailable; cannot send "
                "auth URL for MCP [%s]: %s",
                server_name,
                auth_url,
            )
            return None

    def run(self, drain: Optional[DrainHooks] = None) -> None:
        """Serve Telegram until a stop is requested, then quiesce (blocking).

        Uses PTB's explicit application/updater lifecycle instead of
        ``run_polling`` so PTB installs no stop-signal handlers and stopping
        ingress does not close the bot or the loop. After a stop request (or
        an unexpected polling exit) only the stages that started are unwound,
        in order: close admission, stop the updater, drain admitted handlers,
        wait for *drain*'s owners off the loop, close the transport, await
        accepted sends, shut the application down.
        """
        app = self.build()
        loop = asyncio.new_event_loop()
        # Saved for thread-safe delivery from scheduler/supervisor threads.
        self._loop = loop
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(self._serve(app, drain))
        finally:
            self._close_transport()
            try:
                loop.run_until_complete(loop.shutdown_asyncgens())
            finally:
                asyncio.set_event_loop(None)
                loop.close()

    async def _serve(self, app: Application, drain: Optional[DrainHooks]) -> None:
        """Start the started-stage set, wait for a stop, then quiesce."""
        loop = asyncio.get_running_loop()
        stop = self._shutdown
        wake = asyncio.Event()
        stop.add_waker(lambda: loop.call_soon_threadsafe(wake.set))
        started: set[str] = set()
        before_polling: set[asyncio.Task] = set()
        try:
            if await self._start_stages(app, started, before_polling):
                watched = self._polling_tasks(before_polling)
                if watched:
                    remaining = set(watched)

                    def ended(task: asyncio.Task) -> None:
                        remaining.discard(task)
                        self._polling_ended(task, wake if not remaining else None)

                    for task in watched:
                        task.add_done_callback(ended)
                    await wake.wait()
                if not stop.requested:
                    logger.error("Telegram polling stopped unexpectedly; shutting down gracefully.")
        finally:
            stop.request()  # every exit path converges on the same drain
            await self._quiesce(app, started, drain)

    def _polling_tasks(self, before: set[asyncio.Task]) -> list[asyncio.Task]:
        """Return the pending task(s) that represent updater polling.

        PTB exposes no public signal for a polling exit, so polling is
        observed through its task. The known (private) task name is preferred.
        If no task carries it, the tasks ``start_polling`` created are watched
        instead, and polling counts as ended only when all of them have ended,
        so a renamed task never shuts down a healthy updater. ``all_tasks()``
        lists only pending tasks: an empty result means polling already ended.
        """
        pending = asyncio.all_tasks()
        named = [t for t in pending if t.get_name() == _PTB_POLLING_TASK_NAME]
        if named:
            return named
        own = (
            set(getattr(self, "_send_tasks", ()))
            | set(getattr(self, "_update_tasks", ()))
            | {asyncio.current_task()}
        )
        created = [t for t in pending - before if t not in own and not t.done()]
        if created:
            logger.warning(
                "Telegram polling task %r not found; watching %d task(s) started by "
                "start_polling instead (python-telegram-bot internals may have changed).",
                _PTB_POLLING_TASK_NAME, len(created),
            )
        return created

    @staticmethod
    def _polling_ended(task: asyncio.Task, wake: Optional[asyncio.Event]) -> None:
        """Record why a polling task ended (consuming its exception); wake the serve
        loop when *wake* is given (the last watched task ended)."""
        if not task.cancelled() and task.exception() is not None:
            failure = task.exception()
            _log_ui_failure(
                "Telegram polling task failed", failure, level=logging.ERROR, exc_info=failure
            )
        if wake is not None:
            wake.set()

    async def _start_stages(
        self, app: Application, started: set[str], before_polling: set[asyncio.Task],
    ) -> bool:
        """Start initialize/start/polling, re-checking the stop request between stages.

        Returns True when polling is running; *started* records each stage
        that started so quiesce unwinds exactly those. *before_polling* receives
        the pending tasks that existed just before ``start_polling``.
        """
        if _stop_requested(self):
            return False
        await app.initialize()
        started.add("initialized")
        if _stop_requested(self):
            return False
        await app.start()
        started.add("started")
        with self._transport_lock:
            self._transport_state = _TRANSPORT_OPEN
        await self._post_init(app)
        if _stop_requested(self):
            return False
        before_polling.update(asyncio.all_tasks())
        await app.updater.start_polling(allowed_updates=Update.ALL_TYPES, bootstrap_retries=0)
        started.add("polling")
        return True

    async def _quiesce(
        self, app: Application, started: set[str], drain: Optional[DrainHooks],
    ) -> None:
        """Close admission, request cancellation, prove completion, retire the transport once.

        ``app.stop()`` is only best effort; the handler barrier is the set of
        update tasks the gate admitted. If the owner drain cannot be proven the
        loop and transport stay live and nothing is retired.
        """
        loop = asyncio.get_running_loop()
        if drain is not None:
            drain.close_admission()
        if self.agent is not None:
            self.agent.cancel()  # admitted root turns observe cancellation
            # Admitted root confirmation waits do not observe cancellation; wake
            # them fail-closed (denied) so the handler barrier is not held.
            deny = getattr(self.agent, "deny_confirmations_for_shutdown", None)
            if callable(deny):
                deny()
        owner_wait: Optional[asyncio.Future] = None
        if drain is not None:
            # Supervisor cancellation and queue terminalization start now, off
            # the loop, so a handler waiting for a child cannot deadlock. If the
            # cancellation thread could not start, start the owner drain now:
            # it runs the cancellation itself before any handler barrier.
            if not drain.begin_cancellation():
                try:
                    owner_wait = loop.run_in_executor(None, drain.wait_drained)
                except Exception as exc:  # noqa: BLE001 — retried below; that failure is held
                    _log_ui_failure(
                        "Could not start the owner drain early; retrying after ingress stops",
                        exc,
                        level=logging.WARNING,
                    )
        if "polling" in started and app.updater.running:
            await self._quiesce_step("updater stop", app.updater.stop())
        if "started" in started and app.running:
            await self._quiesce_step("application stop", app.stop())
        await self._await_admitted_updates()
        if drain is not None:
            try:
                # Owner waits are synchronous: keep them off the event loop so
                # completion sends from those owners can still be delivered.
                if owner_wait is None:
                    owner_wait = loop.run_in_executor(None, drain.wait_drained)
                await owner_wait
            except Exception as exc:  # noqa: BLE001 — any unproven drain is held, never retired
                await loop.run_in_executor(None, self._shutdown.hold_unconfirmed)
                if isinstance(exc, DrainUnconfirmedError):
                    raise
                raise DrainUnconfirmedError(UNCONFIRMED_ERROR) from exc
        self._close_transport()
        await self._await_accepted_sends()
        if self._flush_tasks:
            await asyncio.gather(*list(self._flush_tasks), return_exceptions=True)
        if "initialized" in started:
            await self._quiesce_step("application shutdown", app.shutdown())

    async def _await_admitted_updates(self) -> None:
        """Wait until every update task the gate admitted has finished."""
        current = asyncio.current_task()
        while True:
            tasks = [t for t in self._update_tasks if t is not current and not t.done()]
            if not tasks:
                return
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _await_accepted_sends(self) -> None:
        """Wait until every accepted send's loop task, including cleanup, has ended."""
        while True:
            changed = asyncio.Event()
            self._sends_changed = changed
            with self._transport_lock:
                outstanding = self._accepted_sends
            if outstanding == 0:
                return
            await changed.wait()

    @staticmethod
    async def _quiesce_step(name: str, step: Coroutine) -> None:
        """Await one ingress/transport step; a failure is logged, never skips the drain."""
        try:
            await step
        except Exception as exc:  # noqa: BLE001 — later drain steps must still run
            _log_ui_failure(
                "Telegram shutdown step failed", exc, level=logging.WARNING, step=name, exc_info=True
            )

    def _close_transport(self) -> None:
        """Refuse every later send (idempotent)."""
        with self._transport_lock:
            self._transport_state = _TRANSPORT_CLOSED

    def _submit_send(self, coro: Coroutine) -> Optional[Future]:
        """Accept *coro* for delivery on the open transport, or refuse at once.

        Refused (coroutine closed, ``None``) unless the transport is open on a
        running loop; never waits on an unavailable loop. An accepted send is
        counted until its own loop task has finished, cleanup included; the
        returned proxy only reports the outcome, and cancelling it cancels
        the task without ending the accounting early.
        """
        lock = getattr(self, "_transport_lock", None)
        proxy: Optional[Future] = None
        if lock is not None:
            with lock:
                loop = self._loop
                if (
                    self._transport_state == _TRANSPORT_OPEN
                    and loop is not None and loop.is_running()
                ):
                    proxy = Future()
                    self._accepted_sends += 1
                    loop.call_soon_threadsafe(self._start_send, coro, proxy)
        if proxy is None:
            coro.close()
        return proxy

    def _start_send(self, coro: Coroutine, proxy: Future) -> None:
        """On the loop: run an accepted send as a tracked task linked to *proxy*."""
        if proxy.cancelled():
            coro.close()  # never started: nothing to clean up
            self._send_finished()
            return
        loop = asyncio.get_running_loop()
        task = loop.create_task(coro)
        self._send_tasks.add(task)

        def caller_cancelled(future: Future) -> None:
            if future.cancelled():
                loop.call_soon_threadsafe(task.cancel)

        def finished(done: asyncio.Task) -> None:
            self._send_tasks.discard(done)
            try:
                if done.cancelled():
                    proxy.cancel()
                elif done.exception() is not None:
                    proxy.set_exception(done.exception())
                else:
                    proxy.set_result(done.result())
            except InvalidStateError:
                pass  # the caller already cancelled its proxy
            self._send_finished()

        proxy.add_done_callback(caller_cancelled)
        task.add_done_callback(finished)

    def _send_finished(self) -> None:
        """On the loop: retire one accepted send and wake the send barrier."""
        with self._transport_lock:
            self._accepted_sends -= 1
        changed = self._sends_changed
        if changed is not None:
            changed.set()

    async def _refuse_after_stop(self, update: object, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        """Group -1 gate: once stop is requested, refuse updates that start new work."""
        del ctx
        if not _stop_requested(self):
            return self._admit_update()
        query = getattr(update, "callback_query", None)
        data = getattr(query, "data", None) or ""
        if query is not None and data.startswith(_DRAIN_ACCEPTED_CALLBACKS):
            return self._admit_update()
        logger.info("Refusing Telegram update received after shutdown began")
        raise ApplicationHandlerStop

    def _admit_update(self) -> None:
        """Track the current update-processing task as admitted handler work."""
        task = asyncio.current_task()
        if task is not None:
            self._update_tasks.add(task)
            task.add_done_callback(self._update_tasks.discard)

    # ------------------------------------------------------------------
    # Post-init (register bot commands)
    # ------------------------------------------------------------------

    async def _post_init(self, app: Application) -> None:
        commands = [
            BotCommand("start", "Introduction and usage examples"),
            BotCommand("help", "Help and command reference"),
            BotCommand("status", "Agent status, uptime, and token usage"),
            BotCommand("tools", "List available tools"),
            BotCommand("skills", "List available agent skills"),
            BotCommand("models", "List and switch LLM models"),
            BotCommand("effort", "Show or set the active model's reasoning effort"),
            BotCommand("mode", "Set creativity mode"),
            BotCommand("jobs", "List scheduled jobs"),
            BotCommand("agents", "List and manage active sub-agents"),
            BotCommand("prompts", "List/search/show prompts and their status"),
            BotCommand("reset", "Save and clear current task context"),
            BotCommand("verbose", "Toggle live tool-call progress messages"),
            BotCommand("reindex", "Re-embed all tools in the semantic index"),
            BotCommand("pair", "Generate or submit pairing token"),
            BotCommand("unpair", "Remove a user from access list"),
            BotCommand("myid", "Show your Telegram user ID"),
            BotCommand("mcp", "List and manage MCP servers"),
            BotCommand("show_ctx", "Show current system prompt snapshot"),
            BotCommand("context", "Show estimated input tokens and compaction threshold"),
            BotCommand("show_env", "Show runtime environment info"),
            BotCommand("stop", "Cancel the currently running task"),
            BotCommand("resume", "Resume an interrupted run from a saved checkpoint"),
        ]
        try:
            await app.bot.set_my_commands(commands)
            logger.info("Bot commands registered with Telegram.")
        except Exception as exc:
            _log_ui_failure("Could not register bot commands", exc, level=logging.WARNING)
        # Notices enqueued before the loop ran had nothing to flush them.
        task = asyncio.get_running_loop().create_task(self._flush_scheduled_notices())
        self._flush_tasks.add(task)
        task.add_done_callback(self._flush_tasks.discard)
        # Startup notices are part of startup: wait for that flush (bounded, never
        # cancelling it) so its delivery warnings are collected. A flush still
        # running at the bound keeps running as tracked work; shutdown owns it.
        await asyncio.wait({task}, timeout=_STARTUP_NOTICE_FLUSH_TIMEOUT_S)
        # Startup ends here (design D11): close collection, emit BOOT_END and
        # deliver the digest; delivery failures are logged after collection closed.
        await self._deliver_startup_digest(app.bot, agent_logging.finish_startup())

    async def _deliver_startup_digest(
        self, bot: object, summary: "agent_logging.StartupSummary | None"
    ) -> None:
        """Send the startup digest to each authorized user as plain text (design D11)."""
        text = format_startup_digest(summary)
        if text is None:
            return
        recipients = sorted(self.allowed_ids)
        if not recipients:
            logger.info("startup digest not sent: no recipients")
            return
        delivered = 0
        for uid in recipients:
            try:
                await bot.send_message(chat_id=uid, text=text)  # type: ignore[attr-defined]
                delivered += 1
            except Exception as exc:  # noqa: BLE001 - one recipient must not block the others
                _log_ui_failure(
                    "Startup digest delivery failed", exc, level=logging.WARNING, user_id=uid
                )
        agent_logging.get_logger(__name__).info(
            "Startup digest sent", recipients=len(recipients), delivered=delivered
        )

    # ------------------------------------------------------------------
    # Handlers
    # ------------------------------------------------------------------

    def _register_handlers(self) -> None:
        app = self._app
        app.add_handler(CommandHandler("stop", partial(cmd_stop, self)))
        app.add_handler(CommandHandler("start", partial(cmd_start, self)))
        app.add_handler(CommandHandler("help", partial(cmd_help, self)))
        app.add_handler(CommandHandler("status", partial(cmd_status, self)))
        app.add_handler(CommandHandler("reset", partial(cmd_reset, self)))
        app.add_handler(CommandHandler("compress", partial(cmd_compress, self)))
        app.add_handler(CommandHandler("verbose", partial(cmd_verbose, self)))
        app.add_handler(CommandHandler("jobs", partial(cmd_jobs, self)))
        app.add_handler(CommandHandler("tools", partial(cmd_tools, self)))
        app.add_handler(CommandHandler("skills", partial(cmd_skills, self)))
        app.add_handler(CommandHandler("models", partial(cmd_models, self)))
        app.add_handler(CommandHandler("effort", partial(cmd_effort, self)))
        app.add_handler(CommandHandler("mode", partial(cmd_mode, self)))
        app.add_handler(CommandHandler("mcp", partial(cmd_mcp, self)))
        app.add_handler(CommandHandler("reindex", partial(cmd_reindex, self)))
        app.add_handler(CommandHandler("pair", partial(cmd_pair, self)))
        app.add_handler(CommandHandler("unpair", partial(cmd_unpair, self)))
        app.add_handler(CommandHandler("myid", partial(cmd_myid, self)))
        app.add_handler(CommandHandler("agents", partial(cmd_agents, self)))
        app.add_handler(CommandHandler("prompts", partial(cmd_prompts, self)))
        # Hidden diagnostic commands (not registered with BotFather)
        app.add_handler(CommandHandler("show_ctx", partial(cmd_show_ctx, self)))
        app.add_handler(CommandHandler("show_env", partial(cmd_show_env, self)))
        app.add_handler(CommandHandler("context", partial(cmd_context, self)))
        app.add_handler(CommandHandler("memory", partial(cmd_memory, self)))
        app.add_handler(CommandHandler("resume", partial(cmd_resume, self)))
        # Inline button callbacks
        app.add_handler(CallbackQueryHandler(partial(cb_model_switch, self), pattern=r"^model:"))
        app.add_handler(CallbackQueryHandler(partial(cb_models_refresh, self), pattern=r"^models_refresh$"))
        app.add_handler(CallbackQueryHandler(partial(cb_model_select, self), pattern=r"^modelsel:"))
        app.add_handler(CallbackQueryHandler(partial(cb_models_nav, self), pattern=r"^modelsnav:"))
        app.add_handler(CallbackQueryHandler(partial(cb_effort_select, self), pattern=r"^effortsel:"))
        app.add_handler(CallbackQueryHandler(partial(cb_mode_switch, self), pattern=r"^mode:"))
        app.add_handler(CallbackQueryHandler(partial(cb_confirm, self), pattern=r"^confirm_(yes|no|till_reset):"))
        app.add_handler(CallbackQueryHandler(partial(cb_llm_retry, self), pattern=r"^llm_retry:"))
        app.add_handler(CallbackQueryHandler(partial(cb_deferred, self), pattern=r"^deferred_"))
        app.add_handler(CallbackQueryHandler(partial(cb_subagent_confirm, self), pattern=r"^subconfirm_"))
        app.add_handler(CallbackQueryHandler(partial(cb_oauth_cancel, self), pattern=r"^oauth_cancel:"))
        app.add_handler(CallbackQueryHandler(partial(cb_job_details, self), pattern=r"^jobdetails:"))
        # File upload handlers (document, photo, audio, video, voice)
        app.add_handler(MessageHandler(filters.Document.ALL, self._on_file))
        app.add_handler(MessageHandler(filters.PHOTO, self._on_file))
        app.add_handler(MessageHandler(filters.AUDIO, self._on_file))
        app.add_handler(MessageHandler(filters.VIDEO, self._on_file))
        app.add_handler(MessageHandler(filters.VOICE, self._on_file))
        # Catch-all text messages
        app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, self._on_message))
        # Global error handler — catches unhandled exceptions in any handler
        app.add_error_handler(self._error_handler)

    @staticmethod
    def _format_jobs_list(jobs: list, redactor: Optional[Callable[[str], str]] = None) -> str:
        """Render a list of job dicts (from scheduler.list_jobs()) as HTML."""
        return _format_jobs_list_impl(jobs, redactor=redactor)

    async def _on_file(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        """Handle incoming files (documents, photos, audio, video, voice)."""
        if not update.effective_message:
            return
        user = update.effective_user
        if user is None:
            logger.debug("Dropping %s update without effective_user", "_on_file")
            return
        if not self._is_authorized(user.id):
            await self._send_unauthorized(update)
            return

        msg = update.effective_message
        os.makedirs(self._downloads_dir, exist_ok=True)

        # Determine telegram file object + desired filename
        tg_file_id: str | None = None
        filename: str | None = None

        if msg.document:
            tg_file_id = msg.document.file_id
            filename = msg.document.file_name or f"document_{msg.document.file_unique_id}"
        elif msg.photo:
            # Telegram sends multiple resolutions; take the largest (last entry)
            best = msg.photo[-1]
            tg_file_id = best.file_id
            filename = f"photo_{best.file_unique_id}.jpg"
        elif msg.audio:
            tg_file_id = msg.audio.file_id
            filename = msg.audio.file_name or f"audio_{msg.audio.file_unique_id}"
        elif msg.video:
            tg_file_id = msg.video.file_id
            filename = msg.video.file_name or f"video_{msg.video.file_unique_id}.mp4"
        elif msg.voice:
            tg_file_id = msg.voice.file_id
            filename = f"voice_{msg.voice.file_unique_id}.ogg"

        if not tg_file_id or not filename:
            await msg.reply_text("⚠️ Unsupported file type.")
            return

        # Deduplicate: foo.pdf → foo_2.pdf → foo_3.pdf …
        dest = os.path.join(self._downloads_dir, filename)
        if os.path.exists(dest):
            base, ext = os.path.splitext(filename)
            counter = 2
            while os.path.exists(dest):
                dest = os.path.join(self._downloads_dir, f"{base}_{counter}{ext}")
                counter += 1

        status_msg = await msg.reply_text("📥 Downloading…")
        try:
            tg_file = await ctx.bot.get_file(tg_file_id)
            await tg_file.download_to_drive(dest)
            size_kb = os.path.getsize(dest) / 1024
            size_str = f"{size_kb:.1f} KB" if size_kb < 1024 else f"{size_kb / 1024:.1f} MB"
            logger.info("File upload from user %d: %s (%s)", user.id, dest, size_str)

            # If the message has a caption, forward the task to the agent with
            # artifact metadata so the agent knows the saved path and filename.
            # Images additionally receive the file path via the images kwarg.
            caption = (msg.caption or "").strip()
            is_image = bool(msg.photo) or (
                msg.document and (msg.document.mime_type or "").startswith("image/")
            )
            if caption:
                task_text = _task_text_with_artifact(
                    caption, os.path.basename(dest), dest, size_str
                )
                await self._safe_edit(status_msg, f"📥 Saved ({size_str}) — sending to agent…")
                if is_image:
                    await self._run_agent_task(update, ctx, task_text, images=[dest])
                else:
                    await self._run_agent_task(update, ctx, task_text)
            else:
                await self._safe_edit(
                    status_msg,
                    f"📥 Saved: <code>{html.escape(dest)}</code> ({size_str})",
                )
        except Exception as exc:
            _log_ui_failure(
                "File download failed", exc, level=logging.ERROR, user_id=user.id, exc_info=True
            )
            await self._safe_edit(status_msg, f"❌ Download failed: {html.escape(str(exc))}")

    async def _on_message(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.effective_message:
            return
        user = update.effective_user
        if user is None:
            logger.debug("Dropping %s update without effective_user", "_on_message")
            return
        text = (update.effective_message.text or "").strip()
        if not text:
            return
        if not self._is_authorized(user.id):
            await self._send_unauthorized(update)
            return
        logger.info("Message from user %d: %s", user.id, text[:80])
        await self._run_agent_task(update, ctx, text)

    def _session_busy(self) -> bool:
        """Return True while any authorized alias holds the interactive session."""
        return self._session_gate.locked()

    @contextlib.asynccontextmanager
    async def _admitted_session(self) -> AsyncIterator[None]:
        """Hold the session gate, then deliver detached deferred offers outside it.

        Callers refuse or defer when ``_session_busy()``; entering then takes
        the free gate without yielding.  Entering a held gate is a caller bug
        and raises ``RuntimeError`` instead of waiting.  Offers are detached
        with no await before release, so this cleanup never consumes a later
        operation's deferrals; their delivery is best effort.
        """
        if self._session_busy():
            raise RuntimeError("interactive session is already admitted")
        offers: list[str] = []
        try:
            async with self._session_gate:
                try:
                    yield
                finally:
                    offers = self._detach_pending_offers()
        finally:
            await self._deliver_deferred_offers(offers)

    def _detach_pending_offers(self) -> list[str]:
        """Take the tokens awaiting an offer; pointers and payloads stay intact."""
        offers, self._pending_offers = self._pending_offers, []
        return offers

    async def _deliver_deferred_offers(self, tokens: list[str]) -> None:
        """Best-effort Run/Discard offers on each deferred item's original message.

        A token replaced by a newer deferral (or already redeemed) is skipped.
        """
        for token in tokens:
            deferred = self._deferred_messages.get(token)
            if deferred is None or self._current_deferred_token.get(deferred.user_id) != token:
                continue
            await self._send_deferred_prompt(deferred)

    async def _run_agent_task(
        self, update: Update, ctx: ContextTypes.DEFAULT_TYPE, task_text: str,
        images: Optional[list[str]] = None,
        *,
        resume_from: Optional[str] = None,
        announcement: Optional[str] = None,
    ) -> None:
        """Run the agent with a given task, showing streaming progress.

        ``resume_from`` binds a selected checkpoint trace to this request only;
        ``announcement`` (HTML) is sent after the session is reserved.  A
        resume request that finds the session busy is refused, never deferred.

        Only one session operation is admitted at a time across all authorized
        aliases.  If a sender's message arrives while the session is busy, it is stored as a
        *deferred message* (replacing any earlier pending item) and the operator
        is offered explicit Run / Discard controls once the current task ends.
        This prevents concurrent corruption of shared WorkingMemory,
        ShortTermMemory, and LLMClient state without auto-executing stale intent.
        """
        user = update.effective_user
        user_id = user.id if user else 0
        if _stop_requested(self):
            await self._safe_reply(update.effective_message, _SHUTTING_DOWN_TEXT)
            return
        busy = self._session_busy()

        # Never wait for admission: a busy session refuses /resume and defers
        # ordinary messages, returning immediately.
        if busy and resume_from is not None:
            try:
                await update.effective_message.reply_text(RESUME_BUSY_TEXT)
            except Exception as exc:
                _log_ui_failure(
                    "Could not send busy /resume reply", exc, level=logging.WARNING, user_id=user_id
                )
            return
        if busy:
            # Replacing any earlier pending item: drop the previous deferred
            # entry for this user so its (now stale) Run/Discard button resolves
            # to "expired" instead of running an outdated message.
            prev_token = self._current_deferred_token.pop(user_id, None)
            if prev_token is not None:
                self._deferred_messages.pop(prev_token, None)
                if prev_token in self._pending_offers:
                    self._pending_offers.remove(prev_token)
            deferred_token = secrets.token_hex(8)
            self._deferred_messages[deferred_token] = _DeferredMessage(
                task_text=task_text,
                images=list(images or []),
                source_message=update.effective_message,
                user_id=user_id,
                token=deferred_token,
            )
            self._current_deferred_token[user_id] = deferred_token
            self._pending_offers.append(deferred_token)
            preview = html.escape(task_text[:120] + ("…" if len(task_text) > 120 else ""))
            logger.info(
                "User %d: agent busy — message deferred: %s", user_id, task_text[:80]
            )
            try:
                await update.effective_message.reply_text(
                    f"⏳ <b>Agent is busy</b> — your message was saved.\n\n"
                    f"<i>{preview}</i>\n\n"
                    "It will not run automatically (it may be stale after the current task). "
                    "You can run or discard it once the agent is done.",
                    parse_mode=ParseMode.HTML,
                )
            except Exception as exc:  # noqa: BLE001 - best-effort Telegram call
                _log_ui_failure("Busy-session reply failed", exc, level=logging.DEBUG)
            return

        async with self._admitted_session():
            await self._begin_turn()
            cancelling = False
            try:
                if announcement is None or await self._announce(update, announcement, user_id):
                    await self._dispatch_admitted_turn(
                        update, ctx, task_text, images, user_id, resume_from=resume_from,
                    )
            except asyncio.CancelledError:
                cancelling = True
                raise
            finally:
                # Pair the completed _begin_turn even if this waiter is cancelled
                # (repeatedly) while cleanup runs; cancellation re-raises after.
                try:
                    await await_to_completion(asyncio.ensure_future(self._end_turn()))
                except Exception as exc:
                    if not cancelling:
                        raise
                    # Keep the propagating cancellation; do not lose the cleanup error.
                    _log_ui_failure(
                        "Turn cleanup failed while cancelling",
                        exc,
                        level=logging.ERROR,
                        user_id=user_id,
                        exc_info=True,
                    )

    async def _announce(self, update: Update, announcement: str, user_id: int) -> bool:
        """Send the pre-dispatch resume announcement; False means do not dispatch."""
        try:
            await update.effective_message.reply_text(announcement, parse_mode=ParseMode.HTML)
        except Exception as exc:
            _log_ui_failure(
                "Resume announcement failed; not dispatching",
                exc,
                level=logging.WARNING,
                user_id=user_id,
            )
            return False
        return True

    async def _dispatch_admitted_turn(
        self, update: Update, ctx: ContextTypes.DEFAULT_TYPE, task_text: str,
        images: Optional[list[str]], user_id: int,
        resume_from: Optional[str] = None,
    ) -> None:
        """Inner task runner — called with the session gate already held.

        The "Processing" reply is pre-dispatch setup: failure or cancellation
        aborts without a worker.  Everything after dispatch runs in a tracked
        completion task that the gate owner awaits to the end, even if this
        waiter is cancelled; the recorded cancellation is then re-raised.
        """
        try:
            status_msg = await update.effective_message.reply_text("🔄 Processing…")
        except Exception as exc:  # noqa: BLE001 - best-effort Telegram call
            _log_ui_failure("Processing reply failed; turn not dispatched", exc, level=logging.WARNING)
            return
        completion = asyncio.ensure_future(self._complete_turn(
            update, ctx, status_msg, task_text, images, resume_from,
        ))
        await await_to_completion(completion)

    async def _complete_turn(
        self, update: Update, ctx: ContextTypes.DEFAULT_TYPE, status_msg,
        task_text: str, images: Optional[list[str]], resume_from: Optional[str],
    ) -> None:
        """Run the dispatched worker, deliver its result, and finalize the turn."""
        user = update.effective_user
        loop = asyncio.get_running_loop()

        panel = _ProgressPanel(self, status_msg, loop, update, ctx)
        typing_task = asyncio.create_task(panel.typing_loop())

        trace_id = new_trace_id()
        prompt_record = None
        if self._prompt_registry is not None:
            prompt_record = self._prompt_registry.start(trace_id, task_text)

        final_status = "failed"
        try:
            def work() -> str:
                # A turn handed over before a stop but not yet started never runs.
                if _stop_requested(self):
                    return _CANCELLED_RESULT
                return self.agent_handler(
                    user.id, task_text, panel.dispatch_progress, images=images,
                    prompt_id=prompt_record.prompt_id if prompt_record is not None else None,
                    trace_id=trace_id,
                    resume_from=resume_from,
                    milestone_notify_fn=panel.milestone_notify,
                )

            result = await loop.run_in_executor(None, work)
            await self._safe_edit_html(status_msg, panel.build_panel())
            final_status = _classify_final_status(result)
            status_label = "❌ Failed" if final_status == "failed" else "✅ Done"
            await self._safe_edit(status_msg, status_label)
            for chunk in self._split_message(result):
                await self._send_safe(update.effective_message, chunk)
        except Exception as exc:
            _log_ui_failure("Agent error", exc, level=logging.ERROR, user_id=user.id, exc_info=True)
            await self._safe_edit_html(status_msg, panel.build_panel())
            if isinstance(exc, ModelRegistryError) and exc.code == "no_active_selection":
                await self._safe_edit(
                    status_msg,
                    "❌ No model is selected. Use /models to select a model, then retry your request.",
                )
            else:
                await self._safe_edit(status_msg, f"❌ Error: {exc}")
        finally:
            typing_task.cancel()
            await asyncio.gather(typing_task, return_exceptions=True)
            if self._prompt_registry is not None and prompt_record is not None:
                self._prompt_registry.finish(prompt_record.prompt_id, final_status)

    async def _send_deferred_prompt(self, deferred: "_DeferredMessage") -> None:
        """After the active task finishes, ask the operator what to do with the deferred message."""
        preview = html.escape(deferred.task_text[:200] + ("…" if len(deferred.task_text) > 200 else ""))
        img_note = f" + {len(deferred.images)} image(s)" if deferred.images else ""
        keyboard = InlineKeyboardMarkup([[
            InlineKeyboardButton("▶️ Run it",    callback_data=f"deferred_run:{deferred.token}"),
            InlineKeyboardButton("🗑 Discard",   callback_data=f"deferred_discard:{deferred.token}"),
        ]])
        try:
            await deferred.source_message.reply_text(
                f"💤 <b>Deferred message{img_note}</b>\n\n<i>{preview}</i>",
                parse_mode=ParseMode.HTML,
                reply_markup=keyboard,
            )
        except Exception as exc:
            _log_ui_failure(
                "Could not send deferred prompt", exc, level=logging.WARNING, user_id=deferred.user_id
            )

    async def _send_verbose_event(self, bot, chat_id: int, text: str, literal: bool = False) -> None:
        """Send a verbose progress event as a new top-level message (not a reply).

        The Markdown text is converted to HTML first (escaping <, >, & and
        rendering code fences / bold), then chunked via split_message() so no
        content is silently dropped.  Each chunk is a separate Telegram message.
        With *literal* the text is only HTML-escaped (no Markdown parsing).
        """
        import html as _html_mod
        from telegram_formatter import split_message as _split
        chunks = _split(_html_mod.escape(text) if literal else _md_to_html(text))
        for chunk in chunks:
            try:
                await bot.send_message(
                    chat_id=chat_id,
                    text=chunk,
                    parse_mode=ParseMode.HTML,
                )
            except Exception as exc:  # noqa: BLE001 - best-effort Telegram call
                _log_ui_failure("Verbose progress HTML send failed; retrying as plain text", exc, level=logging.DEBUG)
                try:
                    import html as _html
                    await bot.send_message(chat_id=chat_id, text=_html.unescape(chunk)[:4096])
                except Exception as exc:  # noqa: BLE001 - best-effort Telegram call
                    _log_ui_failure("Verbose progress message send failed", exc, level=logging.DEBUG)

    async def _send_file_to_chat(self, message, file_path: str, caption: str) -> None:
        """Send a local file or photo to the chat (called from the progress callback)."""
        import os
        _IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"}
        _MAX_CAPTION = 1024
        ext = os.path.splitext(file_path)[1].lower()
        if caption and len(caption) > _MAX_CAPTION:
            caption = caption[:_MAX_CAPTION - 3] + "…"
        try:
            with open(file_path, "rb") as f:
                if ext in _IMAGE_EXTS:
                    await message.reply_photo(photo=f, caption=caption or None)
                else:
                    await message.reply_document(document=f, caption=caption or None)
        except FileNotFoundError:
            await message.reply_text(
                f"❌ File not found: <code>{html.escape(file_path)}</code>",
                parse_mode=ParseMode.HTML,
            )
        except Exception as exc:
            _log_ui_failure("Failed to send file", exc, level=logging.ERROR, path=file_path)
            await message.reply_text(
                f"❌ Could not send file: {html.escape(str(exc))}",
                parse_mode=ParseMode.HTML,
            )

    async def _send_confirmation_prompt(
        self, message, token: str, tool_name: str, description: str, zone_path: str = ""
    ) -> None:
        """Send an inline-button confirmation prompt for a dangerous operation.

        Per the unified grant-ledger design, dangerous operations now show a
        single row of action buttons:
          * Confirm / Till /reset / Deny for grant-capable file tools.
          * Confirm / Deny only for tools that can never hold standing grants
            (shell, secret_get).
        """
        from confirmation import NO_STANDING_GRANT_TOOLS

        grant_capable = tool_name and tool_name not in NO_STANDING_GRANT_TOOLS and zone_path
        rows = [
            [
                InlineKeyboardButton("✅ Confirm", callback_data=f"confirm_yes:{token}"),
            ]
        ]
        if grant_capable:
            rows[0].append(
                InlineKeyboardButton("✅✅ Till /reset", callback_data=f"confirm_till_reset:{token}")
            )
        rows[0].append(InlineKeyboardButton("❌ Deny", callback_data=f"confirm_no:{token}"))
        keyboard = InlineKeyboardMarkup(rows)
        await message.reply_text(
            f"⚠️ <b>Confirmation required</b>\n\n{_md_to_html(description)}",
            parse_mode=ParseMode.HTML,
            reply_markup=keyboard,
        )

    async def _error_handler(self, update: object, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        """Global PTB error handler — logs with full context and notifies users."""
        _network_errs = (
            httpx.ConnectTimeout,
            httpx.TimeoutException,
            httpx.NetworkError,
        )
        if isinstance(ctx.error, _network_errs):
            _log_ui_failure("Network timeout in update handler (transient)", ctx.error)
            return
        if isinstance(ctx.error, BaseException):
            _log_ui_failure(
                "Unhandled exception in update handler",
                ctx.error,
                level=logging.ERROR,
                exc_info=ctx.error,
            )
        else:
            logger.error("Unhandled exception in update handler", exc_info=ctx.error)
        # Try to notify the user who triggered the error
        try:
            if isinstance(update, Update) and update.effective_message:
                await update.effective_message.reply_text(
                    "❌ An unexpected error occurred. Please try again or use /reset.",
                    parse_mode=ParseMode.HTML,
                )
        except Exception as exc:  # noqa: BLE001 - best-effort Telegram call
            _log_ui_failure("Error notice to user failed", exc, level=logging.DEBUG)

    # Helpers
    # ------------------------------------------------------------------

    async def _safe_edit(self, message, text: str) -> None:
        try:
            await message.edit_text(_md_to_html(text)[:4096], parse_mode=ParseMode.HTML)
        except Exception as exc:  # noqa: BLE001 - best-effort Telegram call
            _log_ui_failure("Message edit failed; retrying as plain text", exc, level=logging.DEBUG)
            try:
                await message.edit_text(text[:4096])
            except Exception as exc:  # noqa: BLE001 - best-effort Telegram call
                _log_ui_failure("Message edit failed", exc, level=logging.DEBUG)

    async def _safe_edit_html(self, message, html_text: str) -> None:
        """Edit a message with pre-built HTML, bypassing _md_to_html conversion.

        Edit-in-place messages have a hard 4096-char Telegram limit and cannot
        be chunked into multiple messages.  When the content exceeds the limit,
        the tail is shown (the most recent log lines are most useful).
        """
        _LIMIT = 4096
        if len(html_text) > _LIMIT:
            # Tail semantics: keep the end; prepend a truncation notice
            tail = html_text[-(_LIMIT - 60):]
            html_text = f"<i>[…log truncated, showing tail]</i>\n{tail}"
        try:
            await message.edit_text(html_text[:_LIMIT], parse_mode=ParseMode.HTML)
        except Exception as exc:  # noqa: BLE001 - best-effort Telegram call
            _log_ui_failure("HTML message edit failed; retrying as plain text", exc, level=logging.DEBUG)
            try:
                await message.edit_text(html_text[:_LIMIT])
            except Exception as exc:  # noqa: BLE001 - best-effort Telegram call
                _log_ui_failure("HTML message edit failed", exc, level=logging.DEBUG)

    @staticmethod
    async def _send_safe(message, text: str) -> None:
        """Convert Markdown to HTML and send; fall back to plain text on any error."""
        try:
            await message.reply_text(_md_to_html(text), parse_mode=ParseMode.HTML)
        except Exception as exc:  # noqa: BLE001 - best-effort Telegram call
            _log_ui_failure("Message reply failed; retrying as plain text", exc, level=logging.DEBUG)
            try:
                await message.reply_text(text)
            except Exception as exc:  # noqa: BLE001 - best-effort Telegram call
                _log_ui_failure("Message reply failed", exc, level=logging.DEBUG)

    async def _safe_reply(self, message, text: str, **kwargs) -> bool:
        """Send a new message; swallow all Telegram/network errors. Returns True on success."""
        try:
            await message.reply_text(text, **kwargs)
            return True
        except Exception as exc:  # noqa: BLE001 - best-effort Telegram call
            _log_ui_failure("Safe reply failed; retrying truncated", exc, level=logging.DEBUG)
            try:
                await message.reply_text(text[:4096])
                return True
            except Exception as exc:  # noqa: BLE001 - best-effort Telegram call
                _log_ui_failure("Safe reply failed", exc, level=logging.DEBUG)
                return False

    def _is_authorized(self, user_id: int) -> bool:
        return user_id in self.allowed_ids if self.security_mode in ("allowlist", "pairing") else False

    async def _send_unauthorized(self, update: Update) -> None:
        user = update.effective_user
        if user is None:
            logger.debug("Dropping %s update without effective_user", "_send_unauthorized")
            return
        uid = user.id
        logger.warning("Unauthorized access attempt from user %d", uid)
        if self.security_mode == "pairing":
            await update.effective_message.reply_text(
                "🔒 Access denied.\n"
                "Ask an authorized user for a pairing token and run:\n"
                "<code>/pair &lt;token&gt;</code>",
                parse_mode=ParseMode.HTML,
            )
        else:
            await update.effective_message.reply_text(
                f"🔒 Access denied. Your ID is <code>{uid}</code>.\n"
                "Ask the admin to add it to the allowed list.",
                parse_mode=ParseMode.HTML,
            )

    @staticmethod
    def _split_message(text: str, limit: int = 4000) -> list[str]:
        """Split text into chunks ≤ limit chars with balanced HTML tags."""
        return _split_message_impl(text, limit)

    def enqueue_scheduled_notice(self, notice: ResultNotice) -> None:
        """Queue a scheduled run-result notice (Telegram HTML) for idle delivery.

        A notice carrying ``details_run_id`` is sent with a Details button.

        Safe to call from any thread.  The notice is sent silently once no
        operator turn is active; it is never persisted, so a restart drops it.
        """
        self._notice_queue.append(notice)
        if self._submit_send(self._flush_scheduled_notices()) is None:
            logger.info("Scheduled notice queued; Telegram transport is not available to flush it")

    async def _begin_turn(self) -> None:
        """Mark an operator turn active, serialized against in-flight notice sends."""
        async with self._notice_gate:
            self._active_turns += 1

    async def _end_turn(self) -> None:
        """Mark an operator turn idle and flush queued notices in the background.

        Call only after the final response is sent and typing has stopped.
        """
        async with self._notice_gate:
            self._active_turns -= 1
        task = asyncio.get_running_loop().create_task(self._flush_scheduled_notices())
        self._flush_tasks.add(task)
        task.add_done_callback(self._flush_tasks.discard)

    async def _flush_scheduled_notices(self) -> None:
        """Send queued notices one at a time, re-checking idleness before each."""
        while True:
            async with self._notice_gate:
                if self._active_turns > 0 or not self._notice_queue:
                    return
                notice = self._notice_queue.popleft()
                await self._send_scheduled_notice(notice)

    async def _send_scheduled_notice(self, notice: ResultNotice) -> None:
        """Send one notice to every allowed user without sound; log, don't retry, on failure.

        The text is sent as a single message: ``format_result_notice`` already
        sized it to Telegram's rendered limit, and splitting would break the
        expandable quote.
        """
        bot = self._app.bot
        notice = ensure_notice_fits(notice)
        extra: dict = {}
        if notice.details_run_id:
            extra["reply_markup"] = InlineKeyboardMarkup([[
                InlineKeyboardButton(
                    "Details", callback_data=details_callback_data(notice.details_run_id),
                ),
            ]])
        for uid in list(self.allowed_ids):
            try:
                await bot.send_message(
                    chat_id=uid, text=notice.text, parse_mode=ParseMode.HTML,
                    disable_notification=True, **extra,
                )
            except Exception as exc:  # noqa: BLE001 - best-effort delivery; history is authoritative
                _log_ui_failure(
                    "Could not send scheduled notice", exc, level=logging.WARNING, user_id=uid
                )

    def send_message_to_users(self, text: str) -> Optional[Future]:
        """
        Send a message to all authorized users (used by the scheduler / built-in tools).
        Safe to call from any thread. Returns the accepted, tracked send future,
        or ``None`` when the transport is unavailable (refused without waiting).
        """
        if not self._app:
            logger.warning("send_message_to_users: app not built yet, dropping message")
            return None

        async def _send():
            bot = self._app.bot
            html_text = _md_to_html(text)
            delivered = 0
            for uid in list(self.allowed_ids):
                try:
                    for chunk in self._split_message(html_text):
                        await bot.send_message(chat_id=uid, text=chunk, parse_mode=ParseMode.HTML)
                    delivered += 1
                except Exception as exc:
                    _log_ui_failure(
                        "Could not send message", exc, level=logging.WARNING, user_id=uid
                    )
            if delivered:
                logger.info("Message delivered to %d user(s) (%d chars)", delivered, len(html_text))

        future = self._submit_send(_send())
        if future is None:
            logger.warning("send_message_to_users: Telegram transport unavailable; message refused")
        return future

    def send_html_to_users(self, html_text: str) -> Optional[Future]:
        """
        Send pre-formatted Telegram HTML to all authorised users.

        Unlike ``send_message_to_users``, this method skips Markdown conversion —
        the caller is responsible for providing valid Telegram HTML.  Use this when
        the message already contains HTML tags (e.g. ``<blockquote expandable>``).
        Safe to call from any thread. Returns the accepted, tracked send future,
        or ``None`` when the transport is unavailable (refused without waiting).
        """
        if not self._app:
            logger.warning("send_html_to_users: app not built yet, dropping message")
            return None

        async def _send():
            bot = self._app.bot
            delivered = 0
            for uid in list(self.allowed_ids):
                try:
                    for chunk in self._split_message(html_text):
                        await bot.send_message(chat_id=uid, text=chunk, parse_mode=ParseMode.HTML)
                    delivered += 1
                except Exception as exc:
                    _log_ui_failure(
                        "Could not send HTML message", exc, level=logging.WARNING, user_id=uid
                    )
            if delivered:
                logger.info("HTML message delivered to %d user(s) (%d chars)", delivered, len(html_text))

        future = self._submit_send(_send())
        if future is None:
            logger.warning("send_html_to_users: Telegram transport unavailable; message refused")
        return future

    def send_subagent_confirmation_prompt(
        self, token: str, tool_name: str, description: str, caller_tag: str = ""
    ) -> Future:
        """Send an inline-button confirmation prompt for a headless sub-agent sensitive action.

        Returns the accepted, tracked send future; raises ``RuntimeError`` when
        the transport is unavailable.

        Safe to call from any thread. Sends to all authorized users because this is a
        personal single-operator assistant — the operator is reachable on any connected client.
        """
        if not self._app:
            raise RuntimeError("Bot not built yet — cannot send sub-agent confirmation prompt")

        tag_text = f" <i>[{html.escape(caller_tag)}]</i>" if caller_tag else ""
        # Route the description through the same Markdown→HTML converter used by
        # the depth-0 confirmation prompt (_send_confirmation_prompt). This
        # HTML-escapes untrusted content (sensitive paths, file_patch diff lines)
        # so that file content containing <, >, & cannot break Telegram HTML
        # parsing — which would make the prompt undeliverable and leave the
        # blocked sub-agent waiting until the confirmation timeout.
        html_text = (
            f"🤖 Sub-agent{tag_text} wants to perform a sensitive file operation:\n\n"
            f"<b>{html.escape(tool_name)}</b>\n"
            f"{_md_to_html(description)}\n\n"
            "Approve or deny this action."
        )
        from confirmation import NO_STANDING_GRANT_TOOLS

        grant_capable = tool_name and tool_name not in NO_STANDING_GRANT_TOOLS
        rows = [
            [
                InlineKeyboardButton("✅ Approve", callback_data=f"subconfirm_yes:{token}"),
            ]
        ]
        if grant_capable:
            rows[0].append(
                InlineKeyboardButton("✅✅ Till /reset", callback_data=f"subconfirm_till_reset:{token}")
            )
        rows[0].append(InlineKeyboardButton("❌ Deny", callback_data=f"subconfirm_no:{token}"))
        keyboard = InlineKeyboardMarkup(rows)

        async def _send():
            bot = self._app.bot
            for uid in list(self.allowed_ids):
                try:
                    await bot.send_message(
                        chat_id=uid,
                        text=html_text,
                        parse_mode=ParseMode.HTML,
                        reply_markup=keyboard,
                    )
                except Exception as exc:
                    _log_ui_failure(
                        "Could not send sub-agent confirm prompt", exc, level=logging.WARNING, user_id=uid
                    )

        future = self._submit_send(_send())
        if future is None:
            raise RuntimeError(
                "send_subagent_confirmation_prompt failed: Telegram transport unavailable"
            )
        return future



# Progress message prefixes that represent agent "actions" (tool calls, results,
# errors, model switches) — shown as new messages in verbose mode.
_VERBOSE_EVENT_PREFIXES = ("🔧", "🖥️", "📄", "✏️", "🤖", "🧠", "🌐", "👁️", "✅ C", "❌", "⚡", "⚠️ ")
