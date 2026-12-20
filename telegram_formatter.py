"""
telegram_formatter.py
---------------------
Pure formatting utilities for Telegram HTML messages.

All functions are stateless and side-effect-free — they accept strings and
return strings. No Telegram API calls, no bot state.
"""

from __future__ import annotations

import html
import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Callable

from catalog_presentation import budget_bound_text, capped, quote_name
from model_effort import EffortIntent, ToggleEffort
from models_dev_schema import ReasoningControls
from model_registry import ActiveModelDetails, DEFAULT_EFFORT_CHOICE, EffortState, ModelMetadata, bounded_selector_evidence
from model_registry import effort_choice_key  # exact rendered-key rule, no copy

if TYPE_CHECKING:
    from agent_logging import StartupSummary
    from model_registry import CatalogView, ModelRecord, ProviderState
    from models_dev_schema import TokenBudget

# ---------------------------------------------------------------------------
# HTML tag sanitisation
# ---------------------------------------------------------------------------

# Telegram HTML only recognises these tags; anything else is rejected.
TELEGRAM_TAGS = frozenset({"b", "i", "s", "u", "code", "pre", "a", "blockquote"})

# Self-contained pattern that matches any opening or closing tag we care about.
_TAG_RE = re.compile(r"<(/?)(\w+)(\s[^>]*)?>", re.DOTALL)


def sanitize_html(text: str) -> str:
    """Ensure all Telegram-HTML tags are properly balanced.

    Walks *text* character-by-character via a regex tag scanner and:
    - keeps every opening tag in ``TELEGRAM_TAGS``, pushing it onto a stack
    - keeps every closing tag only when it matches the current top of the stack
      (drops unmatched / misnested close tags instead of forwarding them)
    - after the full string is consumed, appends synthetic close tags for any
      tags that were opened but never closed (in reverse order)

    Tags outside ``TELEGRAM_TAGS`` (e.g. ``<div>``) are passed through
    unchanged because they were either already HTML-escaped prose that slipped
    through, or placeholders — altering them would corrupt code blocks.

    Inputs that are already valid pass through with zero mutations.

    Examples::

        >>> sanitize_html("<b>hello</b>")
        '<b>hello</b>'
        >>> sanitize_html("<b>unclosed")
        '<b>unclosed</b>'
        >>> sanitize_html("foo <b>bar</b> <i>baz")
        'foo <b>bar</b> <i>baz</i>'
        >>> sanitize_html("<b><i>ok</i></b>")
        '<b><i>ok</i></b>'
    """
    stack: list[str] = []
    result: list[str] = []
    pos = 0

    for m in _TAG_RE.finditer(text):
        # Append everything between previous match end and this tag
        result.append(text[pos:m.start()])
        pos = m.end()

        is_close = bool(m.group(1))
        tag = m.group(2).lower()
        attrs = m.group(3) or ""

        if tag not in TELEGRAM_TAGS:
            # Not a Telegram formatting tag — pass through verbatim
            result.append(m.group(0))
            continue

        if not is_close:
            stack.append(tag)
            result.append(f"<{tag}{attrs}>")
        else:
            if stack and stack[-1] == tag:
                stack.pop()
                result.append(f"</{tag}>")
            # else: drop the unmatched / misnested close tag

    # Append any trailing text after the last tag
    result.append(text[pos:])

    # Close any still-open tags (innermost first)
    for tag in reversed(stack):
        result.append(f"</{tag}>")

    return "".join(result)


# ---------------------------------------------------------------------------
# Message splitting
# ---------------------------------------------------------------------------

# Maximum extra chars sanitize_html may append (one </tag> per tracked tag)
_MAX_TAG_OVERHEAD = 48


def split_message(text: str, limit: int = 4000) -> list[str]:
    """
    Split text into chunks of at most `limit` characters.

    Tries to split at paragraph boundaries (\\n\\n), then line boundaries (\\n),
    then word boundaries, to avoid cutting mid-sentence or mid-HTML-tag.

    Each chunk is passed through ``sanitize_html`` to close any HTML tags that
    were opened in the chunk but not yet closed (e.g. ``<b>`` split across a
    chunk boundary), preventing Telegram API "can't parse entities" errors.

    ``sanitize_html`` can append synthetic close tags after the split point,
    inflating the chunk length.  To guarantee the final chunk never exceeds
    ``limit``, we split against ``effective`` = ``limit`` minus the worst-case
    close-tag overhead (all 8 tracked tags open at once: ~46 chars → 48 buffer).
    """
    effective = limit - _MAX_TAG_OVERHEAD

    if len(text) <= effective:
        return [sanitize_html(text)]

    parts: list[str] = []
    while len(text) > effective:
        chunk = text[:effective]
        # Try to split at a paragraph break
        split_at = chunk.rfind("\n\n")
        if split_at > effective // 2:
            parts.append(sanitize_html(text[:split_at].rstrip()))
            text = text[split_at:].lstrip("\n")
            continue
        # Try to split at a line break
        split_at = chunk.rfind("\n")
        if split_at > effective // 2:
            parts.append(sanitize_html(text[:split_at].rstrip()))
            text = text[split_at:].lstrip("\n")
            continue
        # Try to split at a word boundary
        split_at = chunk.rfind(" ")
        if split_at > effective // 2:
            parts.append(sanitize_html(text[:split_at].rstrip()))
            text = text[split_at:].lstrip(" ")
            continue
        # Hard split — no good boundary found
        parts.append(sanitize_html(text[:effective]))
        text = text[effective:]

    if text:
        parts.append(sanitize_html(text))
    return parts


# ---------------------------------------------------------------------------
# Jobs list formatting
# ---------------------------------------------------------------------------

def format_jobs_list(jobs: list, redactor: Callable[[str], str] | None = None) -> str:
    """Render a list of job dicts (from scheduler.list_jobs()) as HTML.

    *redactor*, when given, masks secrets in saved model selectors before
    they are bounded and HTML-escaped.
    """
    if not jobs:
        return "No scheduled jobs configured."
    lines = [f"📅 <b>Scheduled Jobs</b> ({len(jobs)} total)\n"]
    for job in jobs:
        is_running = job.get("is_running", False)
        if is_running:
            icon = "🔄"
        elif job["enabled"]:
            icon = "✅"
        else:
            icon = "⏸"
        last_run = job.get("last_run") or "never"
        next_run = job.get("next_run")
        stype = job.get("schedule_type", "cron")
        task_label = "🔔 Message" if stype == "once" else "📝 Task"
        task_text = job.get("task", "")
        task_display = html.escape(task_text[:300] + ("…" if len(task_text) > 300 else ""))
        tag_line = f"{icon} <code>{html.escape(job['tag'])}</code>"
        if is_running:
            tag_line += " <i>[running]</i>"
        lines.append(tag_line)
        lines.append(f"   Schedule: {html.escape(job['schedule'])}")
        lines.append(f"   Last run: {html.escape(str(last_run))}")
        if next_run:
            try:
                nr = datetime.fromisoformat(next_run).strftime("%Y-%m-%d %H:%M")
            except Exception:
                nr = next_run
            lines.append(f"   Next run: {html.escape(nr)}")
        lines.append(
            "   Model: <code>"
            f"{html.escape(bounded_selector_evidence(job.get('model'), redact=redactor))}</code>"
        )
        if job.get("preserve_context"):
            lines.append("   🧠 Context: preserved between runs")
        if job.get("last_error"):
            lines.append(f"   ⚠️ Last error: {html.escape(str(job['last_error'])[:120])}")
        if job.get("config_error"):
            error = str(job["config_error"])
            if redactor is not None:
                error = redactor(error)
            lines.append(f"   ⚠️ config_error: {html.escape(error[:400])}")
        lines.append(f"   {task_label}: {task_display}\n")
    lines.append(
        "<i>Tip: /jobs reload · /jobs remove &lt;tag&gt; · /jobs pause &lt;tag&gt; · /jobs resume &lt;tag&gt;\n"
        "Read-only: /jobs history &lt;tag&gt; · /jobs result &lt;execution-id&gt;</i>"
    )
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Markdown → Telegram HTML converter
# ---------------------------------------------------------------------------

def md_to_html(text: str) -> str:
    """
    Convert a Markdown-flavoured string to Telegram HTML (ParseMode.HTML).

    Handles:
      - Fenced code blocks  ```lang\\ncode\\n```  →  <pre><code>…</code></pre>
      - Inline code         `code`                →  <code>…</code>
      - Bold                **text**              →  <b>…</b>
      - Italic              *text*  or _text_     →  <i>…</i>
      - Strikethrough       ~~text~~              →  <s>…</s>
      - Markdown links      [text](url)           →  <a href="url">text</a>
      - Bare URLs           https://…             →  <a href="url">url</a>

    All prose is HTML-escaped so that <, >, & never break the parser.
    Code block contents are also HTML-escaped so that shell/Python snippets
    with <, >, & display correctly inside <pre><code>.
    URLs are extracted before HTML-escaping so that underscores and ampersands
    in query parameters are never misinterpreted as italic/bold markers.
    """
    # ---- Step 1: extract fenced code blocks to protect them ----
    placeholders: list[str] = []

    def _extract_fence(m: re.Match) -> str:
        lang = (m.group(1) or "").strip()
        code = html.escape(m.group(2))
        lang_attr = f' class="language-{html.escape(lang)}"' if lang else ""
        block = f"<pre><code{lang_attr}>{code}</code></pre>"
        placeholders.append(block)
        return f"\x00BLOCK{len(placeholders) - 1}\x00"

    text = re.sub(r"```(\w*)\n?(.*?)```", _extract_fence, text, flags=re.DOTALL)

    # ---- Step 2: extract inline code spans ----
    def _extract_inline(m: re.Match) -> str:
        code = html.escape(m.group(1))
        placeholders.append(f"<code>{code}</code>")
        return f"\x00BLOCK{len(placeholders) - 1}\x00"

    text = re.sub(r"`([^`\n]+)`", _extract_inline, text)

    # ---- Step 2.5: extract URLs before html.escape / markdown processing ----
    def _extract_md_link(m: re.Match) -> str:
        label = html.escape(m.group(1))
        esc_url = html.escape(m.group(2))
        placeholders.append(f'<a href="{esc_url}">{label}</a>')
        return f"\x00BLOCK{len(placeholders) - 1}\x00"

    text = re.sub(r'\[([^\]\n]+)\]\((https?://[^)\s]+)\)', _extract_md_link, text)

    # Bare URLs: wrap in <a> so underscores/& in query params are never
    # touched by the italic regex.
    def _extract_bare_url(m: re.Match) -> str:
        url = m.group(0).rstrip(".,;:!?)'\"")
        esc_url = html.escape(url)
        placeholders.append(f'<a href="{esc_url}">{esc_url}</a>')
        tail = m.group(0)[len(url):]
        return f"\x00BLOCK{len(placeholders) - 1}\x00{tail}"

    text = re.sub(r'https?://[^\s<>"\'`\x00]+', _extract_bare_url, text)

    # ---- Step 3: HTML-escape the remaining prose ----
    text = html.escape(text)

    # ---- Step 4: apply inline formatting to prose ----
    text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text, flags=re.DOTALL)
    text = re.sub(r"\*(?!\*)(.+?)(?<!\*)\*", r"<i>\1</i>", text, flags=re.DOTALL)
    text = re.sub(r"(?<!\w)_(?!_)(.+?)(?<!_)_(?!\w)", r"<i>\1</i>", text, flags=re.DOTALL)
    text = re.sub(r"~~(.+?)~~", r"<s>\1</s>", text, flags=re.DOTALL)

    # ---- Step 5: reinsert extracted blocks ----
    for i, block in enumerate(placeholders):
        text = text.replace(f"\x00BLOCK{i}\x00", block)

    return sanitize_html(text)


# ---------------------------------------------------------------------------
# Scheduled run-result presentation
# ---------------------------------------------------------------------------

#: Telegram's limit on a message's text *after* entity parsing.
TELEGRAM_RENDERED_LIMIT = 4096

#: Telegram's limit on inline-button ``callback_data``, in bytes.
CALLBACK_DATA_LIMIT = 64

#: Prefix of the callback data carried by a result notice's Details button.
DETAILS_CALLBACK_PREFIX = "jobdetails:"

_ANY_TAG_RE = re.compile(r"<[^>]*>")


@dataclass(frozen=True)
class ResultNotice:
    """A formatted run-result notice.

    ``details_run_id`` is non-empty only when the full result is held behind a
    Details control (the notice itself is compact); it is the retained
    execution ID the control must resolve.
    """

    text: str
    details_run_id: str = ""


def rendered_length(html_text: str) -> int:
    """Return the length Telegram counts for ``html_text`` after entity parsing."""
    # Counts code points; Telegram may count UTF-16 units, so non-BMP characters
    # (e.g. emoji) can weigh more there. Fit checks are kept on code points.
    return len(html.unescape(_ANY_TAG_RE.sub("", html_text)))


def bound_display_text(text: str, limit: int = 100) -> str:
    """Return ``text`` ellipsized to at most ``limit`` characters (for summary fields)."""
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "…"


def ensure_notice_fits(notice: ResultNotice) -> ResultNotice:
    """Return ``notice`` if it fits Telegram's rendered limit, else a short fallback.

    The fallback keeps the Details execution (if any) so the retained result
    stays reachable.
    """
    if rendered_length(notice.text) <= TELEGRAM_RENDERED_LIMIT:
        return notice
    if not notice.details_run_id:
        return ResultNotice(
            "⚠️ A scheduled job notice was too long to display; "
            "see job history for the outcome."
        )
    safe_id = html.escape(notice.details_run_id)
    return ResultNotice(
        "⚠️ A scheduled job notice was too long to display.\n"
        f"Execution ID: <code>{safe_id}</code>\n"
        f"Tap Details or send <code>/jobs result {safe_id}</code> to get it.",
        details_run_id=notice.details_run_id,
    )


def format_result_notice(summary_html: str, result: str, run_id: str = "") -> ResultNotice:
    """Format a run result as an expandable quote, or a compact notice if too long.

    ``summary_html`` is trusted Telegram HTML (the caller escapes its parts);
    ``result`` is untrusted plain text and is always escaped.  The summary stays
    outside an ``<blockquote expandable>`` holding the result.  Fit is decided
    on the *rendered* length, so HTML escaping never widens the allowance.  When
    the message would exceed Telegram's limit, only the summary and the
    execution ID are shown; the complete result stays in retained history.
    """
    if not result:
        return ResultNotice(summary_html)
    expandable = (
        f"{summary_html}\n\n"
        f"<blockquote expandable>{html.escape(result)}</blockquote>"
    )
    if rendered_length(expandable) <= TELEGRAM_RENDERED_LIMIT:
        return ResultNotice(expandable)
    size = f"{len(result):,} characters"
    if not run_id:
        return ResultNotice(
            f"{summary_html}\n\nThe result ({size}) is too long to display and "
            "is not available in job history."
        )
    safe_id = html.escape(run_id)
    return ResultNotice(
        f"{summary_html}\n\nThe result ({size}) is too long to display here.\n"
        f"Execution ID: <code>{safe_id}</code>\n"
        f"Tap Details or send <code>/jobs result {safe_id}</code> to get it.",
        details_run_id=run_id,
    )


def run_result_summary(tag: str, status: str, error_type: str, next_run: str) -> str:
    """Return the Telegram-HTML outcome summary for a scheduled run, with the tag bounded."""
    safe_tag = html.escape(bound_display_text(tag))
    if status == "failed":
        return (
            f"<b>⚠️ Scheduled job failed: {safe_tag}</b>\n"
            f"Error type: {html.escape(error_type)}\n"
            f"Next run: {html.escape(next_run)}"
        )
    if status == "cancelled":
        return f"<b>🛑 Scheduled job cancelled: {safe_tag}</b>"
    return f"<b>✅ Scheduled job finished: {safe_tag}</b>"


def build_run_result_notice(
    tag: str, status: str, result: str, error_type: str, next_run: str, run_id: str,
) -> ResultNotice:
    """Build the run-result notice for a scheduled run's terminal outcome.

    The summary stays outside an expandable quote holding the result; a result
    too long for one message is replaced by the execution ID and a Details button.
    """
    summary = run_result_summary(tag, status, error_type, next_run)
    if status == "cancelled":
        return ResultNotice(summary)
    return format_result_notice(summary, result, run_id)


def build_unretained_notice(
    tag: str, status: str, error_type: str, next_run: str,
) -> ResultNotice:
    """Build the notice for a run whose outcome could not be saved to job history.

    It carries the real outcome summary plus an honest note that the result was
    not retained; it has no Details control because no record exists.
    """
    summary = run_result_summary(tag, status, error_type, next_run)
    return ResultNotice(
        f"{summary}\n\nThe result was not retained in job history. "
        "Details are unavailable."
    )


def format_result_document(record: dict) -> bytes:
    """Render a retained execution record as a complete UTF-8 text document.

    The result is appended verbatim after a short plain-text header; it is
    neither escaped nor truncated.
    """
    header = (
        f"Execution ID: {record.get('run_id', '')}\n"
        f"Job: {record.get('tag', '')}\n"
        f"Status: {record.get('status', '')}\n"
        f"Finished: {record.get('ts', '')}\n\n"
    )
    return (header + (record.get("result") or "")).encode("utf-8")


def details_callback_data(run_id: str) -> str:
    """Return Details-button callback data for ``run_id``.

    Raises ``ValueError`` if the data would exceed Telegram's 64-byte limit.
    """
    data = f"{DETAILS_CALLBACK_PREFIX}{run_id}"
    if len(data.encode("utf-8")) > CALLBACK_DATA_LIMIT:
        raise ValueError(
            f"Details callback data for {run_id!r} exceeds {CALLBACK_DATA_LIMIT} bytes"
        )
    return data


# ---------------------------------------------------------------------------
# Provider model catalog (read-only) — task 8.1
# ---------------------------------------------------------------------------

#: Callback data for the /models refresh button. Fixed and opaque: it never
#: carries a model identity, so it needs no expiry/revalidation (task 8.2).
MODELS_REFRESH_CALLBACK = "models_refresh"

#: Entries actually rendered before the list is capped with an overflow note.
_MODELS_DISPLAY_CAP = 20

#: Per-field text bound applied before HTML-escaping, so one long provider or
#: model value can never push the whole message over Telegram's limit.
_CATALOG_FIELD_BOUND = 200

#: Tighter per-token bound for ``/effort`` values: many choice tokens share one
#: line, so each is ellipsized (before escaping) well below the catalog bound.
_EFFORT_TOKEN_BOUND = 60

_SELECTION_STATUS_LABELS = {
    "active": "active",
    "no_selection": "no selection",
    "saved_selection_unavailable": "saved selection unavailable",
}


def _bound_catalog_text(value: str, limit: int = _CATALOG_FIELD_BOUND) -> str:
    """Bound raw text before escaping so truncation never splits an entity."""
    if len(value) > limit:
        return value[: limit - 1] + "…"
    return value


def _capability_label(value: bool | None) -> str:
    """Tri-state label: never conflate "unsupported" with "not yet known"."""
    if value is True:
        return "known-yes"
    if value is False:
        return "known-no"
    return "unknown"


def _catalog_field_line(field_name: str, value_text: str) -> str:
    """One verbose "<field>: <value>" line of provider-reported display metadata."""
    return f"  {html.escape(field_name)}: {html.escape(value_text)}"


_VERBOSE_NAMED_CAP = 6
_VERBOSE_BUDGET_CAP = 3


def _verbose_modalities(values: tuple[str, ...] | None) -> str:
    """Raw (unescaped, bounded) modality text: unknown, none advertised, or the list."""
    if values is None:
        return "unknown"
    if not values:
        return "none advertised"
    return _bound_catalog_text(", ".join(values))


def _verbose_budget(budget: TokenBudget) -> str:
    """Comma-grouped advisory ``min–max``; an absent bound is ``unbounded``."""
    low = budget_bound_text(budget.min_tokens, grouped=True, unknown="unbounded")
    high = budget_bound_text(budget.max_tokens, grouped=True, unknown="unbounded")
    return f"{low}–{high}"


def _verbose_controls(controls: ReasoningControls | None) -> str:
    """Escaped HTML reasoning-controls value: toggle, named values, advisory budgets."""
    if controls is None:
        return "unknown"
    if controls == ReasoningControls():
        return "none advertised"
    clauses = [f"toggle: {'yes' if controls.toggle else 'no'}"]
    if controls.effort_values:
        names, more = capped(controls.effort_values, _VERBOSE_NAMED_CAP)
        named = [_effort_code(value) for value in names] + ([f"+{more} more (see /effort)"] if more else [])
        clauses.append("named: " + ", ".join(named))
    else:
        clauses.append("named: none")
    if controls.budgets:
        shown, more = capped(controls.budgets, _VERBOSE_BUDGET_CAP)
        budgets = ", ".join([_verbose_budget(budget) for budget in shown] + ([f"+{more} more"] if more else []))
        clauses.append(f"token budget: {budgets} (advisory only)")
    return "; ".join(clauses)


def _format_catalog_model(record: "ModelRecord", active_model_id: str | None) -> list[str]:
    """One multi-line, fully-labeled block — used while it still fits the budget."""
    active_mark = "✅" if record.id == active_model_id else "⬜"
    metadata = record.metadata
    return [
        f"{active_mark} <code>{html.escape(_bound_catalog_text(record.id))}</code> — "
        f"{html.escape(_bound_catalog_text(record.display_name))}",
        _catalog_field_line(
            "context_tokens",
            "unknown" if metadata.context_tokens is None else str(metadata.context_tokens),
        ),
        _catalog_field_line(
            "input_tokens",
            "unknown" if metadata.input_tokens is None else str(metadata.input_tokens),
        ),
        _catalog_field_line(
            "output_tokens",
            "unknown" if metadata.output_tokens is None else str(metadata.output_tokens),
        ),
        _catalog_field_line("vision", _capability_label(metadata.vision)),
        _catalog_field_line("tool_calling", _capability_label(metadata.tool_calling)),
        _catalog_field_line("reasoning", _capability_label(metadata.reasoning)),
        _catalog_field_line("input_modalities", _verbose_modalities(metadata.input_modalities)),
        _catalog_field_line("output_modalities", _verbose_modalities(metadata.output_modalities)),
        _catalog_field_line("temperature_param", _capability_label(metadata.temperature)),
        f"  reasoning_controls: {_verbose_controls(metadata.reasoning_controls)}",
    ]


#: Legend for the dense one-line-per-model layout used once the fully
#: labeled layout cannot fit every ~20 capped entries in one message.
_COMPACT_LEGEND = (
    "<i>ctx=context in=input out=output vis=vision tool=tool_calling rsn=reasoning "
    "im=input_modalities om=output_modalities tp=temperature_param rc=reasoning_controls "
    "y=known-yes n=known-no ?=unknown none=known empty "
    "rc:toggle/names/budget:min-max(u=unbounded) 'name'=literal advertised value · effective metadata, advisory only</i>"
)

#: Per-value bound for dynamic strings (modalities, effort names) in a compact row.
_COMPACT_VALUE_BOUND = 24

#: Honest per-model count caps for reasoning controls (overflow is always counted).
_COMPACT_NAMED_CAP = 3
_COMPACT_BUDGET_CAP = 2


def _compact_numeric(value: int | None) -> str:
    return "?" if value is None else str(value)


def _compact_capability(value: bool | None) -> str:
    if value is True:
        return "y"
    if value is False:
        return "n"
    return "?"


def _compact_text(value: str) -> str:
    """Bound one dynamic compact value first, then escape it."""
    return html.escape(_bound_catalog_text(value, _COMPACT_VALUE_BOUND))


def _compact_name(value: str) -> str:
    """Bound, quote as a literal name, then escape only ``&<>`` (text context)."""
    return html.escape(quote_name(_bound_catalog_text(value, _COMPACT_VALUE_BOUND)), quote=False)


def _compact_modalities(values: tuple[str, ...] | None) -> str:
    """``?`` unknown, ``none`` known empty, else the joined list bounded as one field."""
    if values is None:
        return "?"
    if not values:
        return "none"
    return _compact_text(",".join(values))


def _compact_budget(budget: TokenBudget) -> str:
    """Actual ``min-max`` bounds; ``u`` marks an absent bound."""
    low = budget_bound_text(budget.min_tokens, grouped=False, unknown="u")
    high = budget_bound_text(budget.max_tokens, grouped=False, unknown="u")
    return f"{low}-{high}"


def _compact_controls(controls: ReasoningControls | None) -> str:
    """Dense ``rc`` token: toggle, named values and real budget bounds."""
    if controls is None:
        return "?"
    segments: list[str] = ["toggle"] if controls.toggle else []
    names, more_names = capped(controls.effort_values, _COMPACT_NAMED_CAP)
    segments.extend(_compact_name(value) for value in names)
    if more_names:
        segments.append(f"{more_names}more")
    if controls.budgets:
        shown, more = capped(controls.budgets, _COMPACT_BUDGET_CAP)
        bounds = [_compact_budget(budget) for budget in shown] + ([f"+{more}more"] if more else [])
        segments.append("budget:" + ",".join(bounds))
    return "+".join(segments) or "none"


def _format_catalog_model_compact(record: "ModelRecord", active_model_id: str | None) -> str:
    """One dense line carrying every field's value under a legend-mapped short key.

    Keys (``ctx``, ``in``, ... ``rc``) and values (y/n/?) are abbreviated and
    explained once by ``_COMPACT_LEGEND``; every one of the ten keys is always
    present, so a compacted row is never mistaken for a half-rendered one.
    The catalog-wide advisory wording lives in the section header.
    """
    active_mark = "✅" if record.id == active_model_id else "⬜"
    metadata = record.metadata
    fields = " ".join([
        f"ctx:{_compact_numeric(metadata.context_tokens)}",
        f"in:{_compact_numeric(metadata.input_tokens)}",
        f"out:{_compact_numeric(metadata.output_tokens)}",
        f"vis:{_compact_capability(metadata.vision)}",
        f"tool:{_compact_capability(metadata.tool_calling)}",
        f"rsn:{_compact_capability(metadata.reasoning)}",
        f"im:{_compact_modalities(metadata.input_modalities)}",
        f"om:{_compact_modalities(metadata.output_modalities)}",
        f"tp:{_compact_capability(metadata.temperature)}",
        f"rc:{_compact_controls(metadata.reasoning_controls)}",
    ])
    return (
        f"{active_mark} <code>{html.escape(_bound_catalog_text(record.id))}</code> "
        f"{html.escape(_bound_catalog_text(record.display_name))} {fields}"
    )



def _catalog_header_lines(
    view: "CatalogView", *, refresh_failed: bool, refresh_not_saved: bool,
    cache_notice: str | None = None, selection_notice: str | None = None,
) -> list[str]:
    """Title, refresh-outcome warning, and selection lines.

    `refresh_failed` and `refresh_not_saved` are mutually distinct and never
    collapsed into one generic flag: an unexpected exception escaping the
    registry boundary is not the same honest state as a refresh that ran but
    could not be persisted, and neither implies every provider failed — each
    provider's own fresh/stale line (built separately, and budgeted on its
    own) already carries that detail. These lines are always small and
    provider/model-count independent, so they never compete for the budget
    consumed by the — potentially large — provider and model sections.
    """
    lines = ["🤖 <b>Model Catalog</b> (provider-discovered)\n"]
    if refresh_failed:
        lines.append("⚠️ <i>Refresh failed unexpectedly — showing the last known catalog.</i>\n")
    elif refresh_not_saved:
        lines.append("⚠️ <i>Refresh was not saved to the model cache — showing this session's results only.</i>\n")
    # Standing file-state notices (fixed, content-free registry sentences) follow the
    # transient refresh outcome: the saved-selection notice, then the cache notice.
    for notice in (selection_notice, cache_notice):
        if notice:
            lines.append(f"⚠️ <i>{html.escape(notice)}</i>\n")

    selection_label = _SELECTION_STATUS_LABELS.get(view.selection_status, view.selection_status)
    if view.selection_status == "active":
        # An active selector equal to the saved one is "saved"; otherwise it is the
        # in-memory automatic choice, which is never written to the preference.
        saved = view.remembered_model_id == view.active_model_id
        selection_label += " (saved)" if saved else " (automatic, unsaved)"
    lines.append(f"Selection: {html.escape(selection_label)}")
    shown_id = view.active_model_id or view.remembered_model_id
    if shown_id:
        kind = "Active" if view.active_model_id else "Saved"
        lines.append(f"{kind}: <code>{html.escape(_bound_catalog_text(shown_id))}</code>")
    return lines


def _provider_line(state: "ProviderState") -> str:
    """One provider's bounded, escaped freshness line."""
    status_word = "fresh" if state.status == "fresh" else "stale"
    detail = ""
    if state.status != "fresh" and state.sanitized_last_error_code:
        detail = f" ({html.escape(state.sanitized_last_error_code)})"
    return f"  {html.escape(_bound_catalog_text(state.provider_id))}: {status_word}{detail}"


def _providers_header_worst_case(total: int) -> str:
    """Upper-bound header length used only to reserve budget before fitting."""
    if not total:
        return "<b>Providers</b> (none configured)"
    return f"<b>Providers</b> ({total} shown of {total} total)"


def _providers_header_line(total: int, shown: int) -> str:
    """The real provider-section header, computed only after fitting.

    Stays plain when every provider fit (no reason to clutter an unremarkable
    catalog with a count); states "N shown of M total" only when providers
    were actually omitted, so the omission is never silent.
    """
    if not total:
        return "<b>Providers</b> (none configured)"
    if shown < total:
        return f"<b>Providers</b> ({shown} shown of {total} total)"
    return "<b>Providers</b>"


_MODELS_ADVISORY = "(effective metadata, advisory only)"
_EMPTY_CACHE_GUIDANCE = "No models are cached yet. Tap 🔄 Refresh, then choose one with its button."


def _models_header(total: int, first: int, last: int) -> str:
    """Model-section header: advisory-labelled; ``Showing X–Y of N`` or empty-cache guidance."""
    if not total:
        return f"<b>Models</b> {_MODELS_ADVISORY} (none discovered)\n{_EMPTY_CACHE_GUIDANCE}"
    return f"<b>Models</b> {_MODELS_ADVISORY} — Showing {first}–{last} of {total}"


def _fit_lines(lines: list[str], budget: int) -> list[str]:
    """Greedily keep whole lines within `budget`; a line is never split."""
    kept: list[str] = []
    size = 0
    for line in lines:
        added = len(line) + 1
        if size + added > max(budget, 0):
            break
        kept.append(line)
        size += added
    return kept


@dataclass(frozen=True)
class CatalogRenderResult:
    """Rendered catalog text plus the exact model ids that made the final cut.

    `shown_model_ids` is the single source of truth for "what is actually on
    screen" — callers (e.g. the Telegram command layer, to mint per-model
    selection controls) must never re-derive or guess it from the text or
    re-run the fitting algorithm themselves.
    """

    text: str
    shown_model_ids: tuple[str, ...]
    #: Index of the first rendered entry in ``view.models``.
    start: int = 0
    #: One past the last rendered entry; the next page starts here.
    end: int = 0


def format_models_catalog(
    view: "CatalogView", *, refresh_failed: bool = False, refresh_not_saved: bool = False,
    cache_notice: str | None = None, selection_notice: str | None = None,
) -> str:
    """Render a sanitized `CatalogView` as read-only HTML (task 8.1).

    Thin wrapper over `render_models_catalog` kept for existing callers that
    only need text, not the shown-model-id list.
    """
    return render_models_catalog(
        view, refresh_failed=refresh_failed, refresh_not_saved=refresh_not_saved,
        cache_notice=cache_notice, selection_notice=selection_notice,
    ).text


def render_models_catalog(
    view: "CatalogView", *, refresh_failed: bool = False, refresh_not_saved: bool = False,
    cache_notice: str | None = None, selection_notice: str | None = None, start: int = 0,
) -> CatalogRenderResult:
    """Render one page of a sanitized `CatalogView` as read-only HTML, and
    report which model ids were actually displayed (task 8.2 shared seam).

    The page begins at entry ``start`` and holds at most 20 complete entries;
    the result's ``end`` is where the next page begins (advance by the number
    actually rendered). Room for at least one compact entry is reserved before
    provider details are fitted, so every nonempty page makes progress.

    Only whitelisted `CatalogView`/`ProviderState`/`ModelRecord` fields are
    used — never raw connections, credentials, or provider exception text.
    No canonical model id is embedded in any callback data here; this is a
    pure render — minting opaque selection tokens from `shown_model_ids` is
    the caller's responsibility, not this function's.

    Both the provider section and the model section are budgeted as part of
    one overall 4096-char message: providers are fit first (whole, escaped
    lines only — never split), any omission is stated explicitly, and model
    entries then get whatever room remains. Entries are budgeted as whole,
    fully-labeled blocks — never cut mid field — and every "shown" count is
    computed only *after* fitting, so it is always the true number of
    complete entries that made it into the message, never a pre-truncation
    cap. The fully labeled model layout is used whenever it fits; otherwise
    every capped entry switches together to a dense one-line-per-model
    layout (with a legend) that keeps every field name, value, and source
    but drops verbose wording, so ordinary catalogs can still show the full
    ~20-entry cap within one message even when many providers are present.
    """
    header_lines = _catalog_header_lines(
        view, refresh_failed=refresh_failed, refresh_not_saved=refresh_not_saved,
        cache_notice=cache_notice, selection_notice=selection_notice,
    )

    provider_total = len(view.providers)
    provider_lines_all = [_provider_line(state) for state in view.providers]
    providers_header_worst = _providers_header_worst_case(provider_total)

    model_total = len(view.models)
    start = min(max(start, 0), model_total)
    candidates = view.models[start:start + _MODELS_DISPLAY_CAP]
    # Worst-case header: every range number is at most as long as the total.
    models_header = _models_header(model_total, model_total, model_total)

    provider_trailer_worst = (
        f"\n…+{provider_total} more providers not shown ({provider_total} total)" if provider_total else ""
    )
    scaffold = "\n".join(header_lines + ["", providers_header_worst, "", models_header])
    # Reserve room for at least one compact entry before optional provider
    # details, so every nonempty page makes forward progress.
    entry_reserve = (
        len(_COMPACT_LEGEND) + len(_format_catalog_model_compact(candidates[0], view.active_model_id)) + 2
        if candidates else 0
    )
    provider_budget = TELEGRAM_RENDERED_LIMIT - len(scaffold) - len(provider_trailer_worst) - entry_reserve
    kept_providers = _fit_lines(provider_lines_all, provider_budget)
    providers_shown = len(kept_providers)

    prefix_text = "\n".join(header_lines) + "\n\n" + _providers_header_line(provider_total, providers_shown)
    if kept_providers:
        prefix_text += "\n" + "\n".join(kept_providers)
    if provider_total > providers_shown:
        prefix_text += f"\n…+{provider_total - providers_shown} more providers not shown ({provider_total} total)"
    prefix_text += "\n"

    model_budget = TELEGRAM_RENDERED_LIMIT - len(prefix_text) - len(models_header)

    verbose_blocks = [_format_catalog_model(record, view.active_model_id) for record in candidates]
    verbose_body = "\n".join(line for block in verbose_blocks for line in block)
    # The body follows the header after one newline, so it counts too.
    if (len(verbose_body) + 1 if verbose_body else 0) <= model_budget:
        shown_models = len(candidates)
        body_text = verbose_body
    else:
        compact_blocks = [[_format_catalog_model_compact(record, view.active_model_id)] for record in candidates]
        kept_blocks = _fit_blocks(compact_blocks, model_budget - (len(_COMPACT_LEGEND) + 1 if candidates else 0))
        shown_models = len(kept_blocks)
        body_lines = ([_COMPACT_LEGEND] if kept_blocks else []) + [
            line for block in kept_blocks for line in block
        ]
        body_text = "\n".join(body_lines)

    text = prefix_text + _models_header(model_total, start + 1, start + shown_models)
    if body_text:
        text += "\n" + body_text
    shown_model_ids = tuple(record.id for record in candidates[:shown_models])
    return CatalogRenderResult(text, shown_model_ids, start, start + shown_models)


def _fit_blocks(blocks: list[list[str]], budget: int) -> list[list[str]]:
    """Greedily keep whole multi-line blocks within `budget`; never splits one."""
    kept: list[list[str]] = []
    size = 0
    for block in blocks:
        block_text = "\n".join(block)
        added = len(block_text) + 1
        if size + added > max(budget, 0):
            break
        kept.append(block)
        size += added
    return kept


def _effort_label(intent: EffortIntent | None) -> str:
    """Render one effort intent as its exact rendered choice key."""
    if intent is None:
        return DEFAULT_EFFORT_CHOICE
    if isinstance(intent, ToggleEffort):
        return "toggle:on" if intent.enabled else "toggle:off"
    return effort_choice_key(intent.value)


def _effort_code(value: str) -> str:
    """Bound raw text first, then escape, then wrap in ``<code>``."""
    return f"<code>{html.escape(_bound_catalog_text(value, _EFFORT_TOKEN_BOUND))}</code>"


#: Fixed-order capability flags shown by ``/status`` (only ``True`` flags are listed).
_STATUS_CAPABILITY_LABELS = (("reasoning", "reasoning"), ("tool_calling", "tools"), ("vision", "image input"))


def _status_capabilities(metadata: ModelMetadata) -> str:
    """Known-true capabilities in fixed order; ``none`` if all false, else ``unknown``."""
    flags = [(getattr(metadata, field), label) for field, label in _STATUS_CAPABILITY_LABELS]
    true_labels = [label for value, label in flags if value is True]
    if true_labels:
        return ", ".join(true_labels)
    return "none" if all(value is False for value, _ in flags) else "unknown"


def _status_context(value: object) -> str:
    """Exact comma-grouped positive context size plus `` tokens``, else ``unknown``."""
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return f"{value:,} tokens"
    return "unknown"


def render_status_model_details(details: ActiveModelDetails) -> str:
    """Render the ``/status`` effort and capabilities/context lines (HTML)."""
    capabilities = html.escape(_status_capabilities(details.metadata))
    context = html.escape(_status_context(details.metadata.context_tokens))
    return (
        f"   Effort (new runs): {_effort_code(_effort_label(details.effective_effort))}\n"
        f"   Capabilities: {capabilities} · Context: {context}"
    )


_EFFORT_NO_SNAPSHOT_NOTICE = (
    "⚠️ <i>No public metadata for this model yet. Run /models to refresh; default remains available.</i>"
)


#: Character budget for the rendered ``Choices:`` tokens, leaving ample room
#: under Telegram's 4096-character message limit for the fixed lines.
_EFFORT_CHOICES_BUDGET = 3000


def _effort_choice_tokens(keys: tuple[str, ...]) -> str:
    """Join choice tokens in map order, capped with an explicit overflow count."""
    rendered = [_effort_code(key) for key in keys]
    kept = _fit_lines(rendered, _EFFORT_CHOICES_BUDGET)
    text = " ".join(kept)
    if len(kept) < len(rendered):
        text += f" (+{len(rendered) - len(kept)} more; send /effort &lt;exact choice&gt; directly)"
    return text


def render_effort_state(state: EffortState, *, snapshot_available: bool = True) -> str:
    """Render bare ``/effort``: selector, saved/effective effort and compact choices.

    Without a public snapshot a fixed ``/models`` refresh notice precedes the
    choices; it is informational only and never triggers any refresh.
    """
    tokens = _effort_choice_tokens(tuple(state.choices))
    lines = [
        "🧠 <b>Effort</b>",
        f"Model: {_effort_code(state.selector)}",
        f"Saved: {_effort_code(_effort_label(state.saved))}",
        f"Effective: {_effort_code(_effort_label(state.effective))}  (New runs only)",
    ]
    if state.saved != state.effective:
        lines.append("<i>Saved choice is no longer offered; using default.</i>")
    if not snapshot_available:
        lines.append(_EFFORT_NO_SNAPSHOT_NOTICE)
    lines += [
        f"Choices: {tokens}",
        "",
        "Send <code>/effort &lt;choice&gt;</code> to change it.",
    ]
    return "\n".join(lines)


#: Plain-text character bound for one effort button label.
_EFFORT_BUTTON_BOUND = 40

_EFFORT_BUTTON_FIXED = {"default": "Default", "toggle:on": "Toggle: On", "toggle:off": "Toggle: Off"}


def effort_button_label(key: str) -> str:
    """Plain (unescaped) button label for a rendered choice key.

    Fixed keys get friendly labels; a ``level:``-escaped key shows the
    advertised name. Control characters become spaces, then the text is bounded.
    """
    fixed = _EFFORT_BUTTON_FIXED.get(key)
    if fixed is not None:
        return fixed
    name = key[len("level:"):] if key.startswith("level:") else key
    clean = "".join(" " if unicodedata.category(ch) == "Cc" else ch for ch in name)
    return _bound_catalog_text(clean, _EFFORT_BUTTON_BOUND)


def render_effort_saved(selector: str, choice: str, *, recovered: bool = False) -> str:
    """Confirm one durably saved rendered choice; it applies to new runs only."""
    verb = "Recovered and set effort to" if recovered else "Effort set to"
    return (
        f"✅ {verb} {_effort_code(choice)} for {_effort_code(selector)}.\n"
        "New runs only — the current run, if any, is unaffected."
    )


def render_effort_rejected(choice: str, state: EffortState) -> str:
    """Reject an unadvertised typed choice, echoing it safely with current choices."""
    return (
        f"❌ {_effort_code(choice)} isn't a current choice for {_effort_code(state.selector)}.\n"
        f"Choices: {_effort_choice_tokens(tuple(state.choices))}\n"
        "Send /effort to see current choices."
    )


_DIGEST_MAX_LINES = 10
_DIGEST_MAX_LINE_CHARS = 200


def format_startup_digest(summary: "StartupSummary | None") -> str | None:
    """Render the plain-text startup digest (design D11), or ``None`` when clean.

    The header uses the full counters; lines group the retained (already
    masked) records by ``(logger, msg)`` in first-occurrence order, each at
    most 200 characters with its ``×count`` suffix, at most 10 lines, then
    ``…and K more (see logs)`` for the remaining groups.
    """
    if summary is None or (summary.warnings == 0 and summary.errors == 0):
        return None
    groups: dict[tuple[str, str], int] = {}
    for record in summary.records:
        key = (str(record.get("logger") or "?"), str(record.get("msg") or ""))
        groups[key] = groups.get(key, 0) + 1
    lines = [f"⚠️ Started with {summary.warnings} warning(s), {summary.errors} error(s)"]
    for (logger_name, msg), count in list(groups.items())[:_DIGEST_MAX_LINES]:
        suffix = f" ×{count}"
        body = " ".join(f"{logger_name}: {msg}".split())
        room = _DIGEST_MAX_LINE_CHARS - len(suffix)
        if len(body) > room:
            body = body[: room - 1] + "…"
        lines.append(body + suffix)
    remaining = len(groups) - _DIGEST_MAX_LINES
    if remaining > 0:
        lines.append(f"…and {remaining} more (see logs)")
    return "\n".join(lines)
