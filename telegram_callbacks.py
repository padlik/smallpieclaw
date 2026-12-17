"""Inline-button callback handlers for the Telegram bot interface."""

from __future__ import annotations

import asyncio
import functools
import html
import io
import logging
import os
from typing import TYPE_CHECKING

import agent_logging
from telegram import CallbackQuery, Update
from telegram.error import TelegramError
from telegram.constants import ParseMode
from telegram.ext import ContextTypes

from telegram_commands import (
    _apply_mode,
    _MODE_DESCRIPTIONS,
    _capture_models_catalog,
    _models_catalog_keyboard,
    _open_catalog_page_one,
    _principal_id,
)

if TYPE_CHECKING:
    from telegram_interface import TelegramInterface
    from telegram_models_browse import MessageGate

    assert TelegramInterface

logger = logging.getLogger(__name__)


def _log_ui_failure(
    msg: str, exc: BaseException, *, level: int = logging.DEBUG, **fields: object
) -> None:
    """Record a handled Telegram UI failure with ``error_type``/``err`` as fields (design D8)."""
    agent_logging.log_failure(
        __name__, msg, agent_logging.classify_failure(exc), level=level, **fields
    )


def _log_class_only(msg: str, exc: BaseException) -> None:
    """Record a handled failure by ``error_type`` only, never its message (design D8).

    Used where the handler's contract forbids echoing or logging error detail.
    When ``error_type`` is a code, the exception class is added as ``cause``.
    """
    failure = agent_logging.classify_failure(exc, with_message=False)
    cause = type(exc).__name__
    fields = {"cause": cause} if failure.error_type != cause else {}
    agent_logging.log_failure(__name__, msg, failure, with_message=False, **fields)


async def _ack_query(query) -> None:
    """Best-effort button-press acknowledgment (Telegram requires within ~10 s)."""
    try:
        await query.answer()
    except Exception as exc:
        _log_ui_failure("Callback query answer failed", exc, level=logging.WARNING)


def _require_cb_auth(fn):
    """Decorator: reject unauthorized callers before running a callback handler."""

    @functools.wraps(fn)
    async def _wrapper(
        iface: "TelegramInterface", update: Update, ctx: ContextTypes.DEFAULT_TYPE
    ) -> None:
        query = update.callback_query
        caller = query.from_user
        caller_id = caller.id if caller else None
        if caller_id is None or not iface._is_authorized(caller_id):
            try:
                await query.answer("⛔ Not authorized.", show_alert=True)
            except Exception as exc:  # noqa: BLE001 - best-effort Telegram UI call
                _log_ui_failure("Callback authorization answer failed", exc)
            return
        return await fn(iface, update, ctx)

    return _wrapper


@_require_cb_auth
async def cb_confirm(iface: "TelegramInterface", update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle Confirm / Till /reset / Deny confirmation button presses.

    For grant-capable file tools, the pressed button creates a corresponding
    grant on the depth-0 ledger (prompt or session lifetime) before resuming
    the agent. Shell/secret_get never receive standing grants — their prompts
    only render Confirm/Deny and no ledger entry is created.
    """
    query = update.callback_query
    data = query.data  # "confirm_yes:<token>" | "confirm_no:<token>" | "confirm_till_reset:<token>"

    action = data.split(":", 1)[0]
    token = data.split(":", 1)[1]
    confirmed = action != "confirm_no"
    is_session = action == "confirm_till_reset"

    builtin = getattr(getattr(iface, "agent", None), "builtin_executor", None)
    tool_name = ""
    zone_paths = ()
    if builtin is not None:
        entry = builtin._pending.get(token)
        if entry is not None:
            tool_name, _args = entry
        zone_paths = builtin._pending_confirmations.zone_paths(token)
        # single-key dict reads are GIL-atomic; staged entries are never re-keyed

    logger.info(
        "Confirmation callback: action=%s token=%s agent=%s",
        action, token[:8], "set" if iface.agent else "None",
    )

    # Grant bookkeeping before resume, but never let grant failure lose the op.
    if confirmed and iface.agent and tool_name and zone_paths:
        try:
            from confirmation import GrantLifetime

            ledger = iface.agent._confirmation.grant_ledger
            lifetime = GrantLifetime.SESSION if is_session else GrantLifetime.PROMPT
            for approved_path in zone_paths:
                ledger.add(tool_name, os.path.dirname(approved_path), lifetime, scope_owner=None)
        except Exception as exc:
            _log_ui_failure(
                "Confirmation grant bookkeeping failed",
                exc,
                level=logging.WARNING,
                token=token[:8],
                exc_info=True,
            )

    # Resume the agent FIRST — before any Telegram API calls that might fail
    if iface.agent:
        iface.agent.resume(token, confirmed)
    else:
        logger.warning("_cb_confirm: iface.agent is None — cannot resume agent")

    # Acknowledge the button press (best-effort; Telegram requires this within ~10s)
    await _ack_query(query)

    # Edit the message to reflect the decision (best-effort)
    if confirmed:
        if is_session:
            result_text = "✅✅ Confirmed until /reset — executing…"
        else:
            result_text = "✅ Confirmed for this prompt — executing…"
    else:
        result_text = "❌ Denied."
    try:
        await query.edit_message_text(
            f"⚠️ <b>Confirmation</b>\n\n{result_text}",
            parse_mode=ParseMode.HTML,
        )
    except Exception as exc:
        _log_ui_failure("Confirmation message edit failed", exc)


_LLM_RETRY_EXPIRED_TEXT = (
    "⌛ These LLM error buttons have expired. "
    "Use /resume to continue any saved progress."
)


@_require_cb_auth
async def cb_llm_retry(iface: "TelegramInterface", update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Acknowledge a stale ``llm_retry:*`` button as expired and point to ``/resume``.

    Live LLM Retry/Cancel cards no longer exist. Messages sent before the upgrade
    may still carry the buttons; pressing one never starts a run, authorizes an
    attempt, or touches a checkpoint. Authentication is enforced by the decorator.
    """
    query = update.callback_query
    await _ack_query(query)
    try:
        await query.edit_message_text(_LLM_RETRY_EXPIRED_TEXT)
    except Exception as exc:
        _log_ui_failure("Expired LLM button edit failed", exc)


@_require_cb_auth
async def cb_model_switch(iface: "TelegramInterface", update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Refuse a stale raw ``model:<name>`` callback.

    Selection goes through opaque `/models` tokens only; this handler never
    mutates the selection or the preference and only asks to reopen `/models`.
    """
    query = update.callback_query
    await _ack_query(query)
    try:
        await query.edit_message_text(_MODELS_REOPEN_TEXT)
    except Exception as exc:  # noqa: BLE001 - best-effort Telegram UI call
        _log_ui_failure("Stale model button edit failed", exc)


_EFFORT_REOPEN_TEXT = "⌛ This selection is no longer valid. Send /effort to see current choices."
_EFFORT_UNKNOWN_TEXT = "❌ Could not confirm the effort change. Send /effort to check the saved value."


async def _ack_effort_query(query: CallbackQuery) -> None:
    """Acknowledge an effort button press; a Telegram failure is logged by fixed label only."""
    try:
        await query.answer()
    except TelegramError as exc:
        _log_class_only("effort selection acknowledgement failed", exc)


@_require_cb_auth
async def cb_effort_select(iface: "TelegramInterface", update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Redeem an opaque `/effort` button through ``registry.set_effort`` only.

    The token's selector, selection revision and exact choice key are passed
    to the registry, which atomically rechecks the active target, revision
    and current choices and persists before any success is shown. Every
    stale cause (unknown, expired, foreign, changed model, removed choice)
    gets one generic reopen message; nothing about the token is logged.
    Any other ordinary registry failure has an unknown outcome and gets fixed
    "could not confirm" copy; cancellation propagates.
    """
    from model_registry import ModelRegistryError
    from telegram_commands import _EFFORT_SAVE_FAILED
    from telegram_formatter import render_effort_saved

    query = update.callback_query
    registry = getattr(iface, "model_registry", None)
    tokens = getattr(iface, "effort_tokens", None)
    user_id = _principal_id(query.from_user.id if query.from_user else None)
    chat_id = _callback_chat_id(update)

    issuance = None
    if registry is not None and tokens is not None and user_id is not None and chat_id is not None:
        issuance = tokens.resolve(query.data, user_id=user_id, chat_id=chat_id)

    text = _EFFORT_REOPEN_TEXT
    if issuance is not None:
        try:
            result = await asyncio.to_thread(
                registry.set_effort, issuance.selector, issuance.choice,
                expected_selection_revision=issuance.selection_revision,
            )
        except ModelRegistryError as exc:
            if exc.code == "persistence_failed":
                text = _EFFORT_SAVE_FAILED
        except Exception as exc:  # contain any ordinary registry failure; the outcome is unknown
            _log_class_only("effort selection failed unexpectedly", exc)
            text = _EFFORT_UNKNOWN_TEXT
        else:
            text = render_effort_saved(issuance.selector, issuance.choice, recovered=result.status == "recovered")

    await _ack_effort_query(query)
    try:
        await query.edit_message_text(text, parse_mode=ParseMode.HTML)
    except TelegramError:
        logger.debug("Could not edit effort selection message")


@_require_cb_auth
async def cb_models_refresh(iface: "TelegramInterface", update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Force the real provider catalog refresh and edit the /models message to page one.

    Bypasses the automatic-attempt cooldown. A successful edit replaces that
    message's browse state; already-issued Select tokens stay valid. The edit
    is skipped when a later-tapped refresh or selection already replaced the
    message.
    """
    from telegram_models_browse import browse_store

    query = update.callback_query
    # Take the ticket at tap time, before any await, so a later-tapped
    # selection or refresh always wins regardless of acknowledgment delays.
    gate = _catalog_message_gate(iface, update)
    ticket = gate.issue()
    await _ack_query(query)

    registry = getattr(iface, "model_registry", None)
    if registry is None:
        async with gate.lock:
            if not gate.may_apply(ticket):
                return
            try:
                await query.edit_message_text("❌ Model catalog not available.")
            except Exception as exc:
                _log_ui_failure("Models catalog unavailable edit failed", exc)
                return
            gate.applied(ticket)
        return

    snapshot = await _capture_models_catalog(registry, refresh=True)
    async with gate.lock:
        if not gate.may_apply(ticket):
            return  # a later refresh or selection already replaced this message
        result, keyboard, token = _open_catalog_page_one(
            iface, snapshot,
            user_id=query.from_user.id if query.from_user else None,
            chat_id=_callback_chat_id(update),
        )
        try:
            await query.edit_message_text(result.text, parse_mode=ParseMode.HTML, reply_markup=keyboard)
        except Exception as exc:
            _log_ui_failure("Models catalog message edit failed", exc)
            return
        gate.applied(ticket)
        message_id = _callback_message_id(update)
        if token is not None and message_id is not None:
            browse_store(iface).bind(token, message_id)


_MODELS_NAV_REOPEN_TEXT = "⌛ This catalog page is no longer available. Send /models to reopen it."


@_require_cb_auth
async def cb_models_nav(iface: "TelegramInterface", update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Show another page of an open /models message from its captured snapshot.

    Never refreshes providers, fetches public metadata, selects, or writes a
    preference. Unknown, expired or foreign callbacks edit nothing: the tapper
    is only asked to reopen `/models`, and the owner's state is untouched.
    """
    from telegram_models_browse import browse_store, parse_nav_callback

    query = update.callback_query
    parsed = parse_nav_callback(query.data)
    user_id = _principal_id(query.from_user.id if query.from_user else None)
    chat_id = _callback_chat_id(update)
    message_id = _callback_message_id(update)
    if parsed is None or user_id is None or chat_id is None or message_id is None:
        await _reject_models_nav(query)
        return
    token, page = parsed
    gate = _catalog_message_gate(iface, update)
    async with gate.lock:
        # Validate under the message's gate, so an edit that replaced this
        # message's state (refresh, selection) cannot be overwritten here.
        state = browse_store(iface).lookup(token, user_id=user_id, chat_id=chat_id, message_id=message_id)
        if state is None or page >= len(state.starts):
            await _reject_models_nav(query)
            return
        result = state.snapshot.render(state.starts[page])
        state.record_page(page, result)
        keyboard = _models_catalog_keyboard(
            iface, state.snapshot, result, user_id=user_id, chat_id=chat_id, nav_token=token, page=page,
        )
        await _ack_query(query)
        try:
            await query.edit_message_text(result.text, parse_mode=ParseMode.HTML, reply_markup=keyboard)
        except Exception as exc:
            _log_ui_failure("Models catalog page edit failed", exc)


async def _reject_models_nav(query: CallbackQuery) -> None:
    """Ask the tapper to reopen `/models`; edits nothing."""
    try:
        await query.answer(_MODELS_NAV_REOPEN_TEXT, show_alert=True)
    except Exception as exc:
        _log_ui_failure("Models navigation reject answer failed", exc, level=logging.WARNING)


def _callback_message_id(update: Update) -> int | None:
    """The id of the message the callback's button sits on, if known."""
    query = update.callback_query
    return _principal_id(getattr(getattr(query, "message", None), "message_id", None))


def _catalog_message_gate(iface: "TelegramInterface", update: Update) -> "MessageGate":
    """The shared gate for this catalog message; a private one when it cannot be identified."""
    from telegram_models_browse import MessageGate, message_coordinator

    chat_id = _callback_chat_id(update)
    message_id = _callback_message_id(update)
    if chat_id is None or message_id is None:
        return MessageGate()
    return message_coordinator(iface).gate(chat_id, message_id)


_MODELS_REOPEN_TEXT = "⌛ This selection is no longer valid. Send /models to see the current catalog."
_MODELS_SAVE_FAILED_TEXT = (
    "❌ Could not save the model selection. Your previous selection is unchanged. "
    "Send /models to try again."
)
_MODELS_SELECT_FAILED_TEXT = "❌ Model selection failed. Send /models to try again."


def _callback_chat_id(update: Update) -> int | None:
    """Return the chat the pressed button lives in, or ``None`` if unknown."""
    message = getattr(update.callback_query, "message", None)
    chat_id = _principal_id(getattr(getattr(message, "chat", None), "id", None))
    if chat_id is None:
        chat_id = _principal_id(getattr(getattr(update, "effective_chat", None), "id", None))
    return chat_id


@_require_cb_auth
async def cb_model_select(iface: "TelegramInterface", update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Redeem an opaque `/models` selection token and persist the choice.

    The registry write completes before any acknowledgment or success edit,
    so the user is never told about a selection that was not durably saved.
    Every rejection (missing registry, unknown, expired or foreign token,
    malformed selector, unconfigured connection) asks the user to reopen
    `/models`; no error detail is ever echoed or logged. Cache membership is
    never checked: a candidate removed by a later refresh still selects.
    """
    from model_registry import ModelRegistryError
    from telegram_models_browse import browse_store

    query = update.callback_query
    registry = getattr(iface, "model_registry", None)
    token_cache = getattr(iface, "model_selection_tokens", None)
    user_id = _principal_id(query.from_user.id if query.from_user else None)
    chat_id = _callback_chat_id(update)

    gate = _catalog_message_gate(iface, update)
    ticket = gate.issue()

    canonical_id = None
    if registry is not None and token_cache is not None and user_id is not None and chat_id is not None:
        canonical_id = token_cache.resolve(query.data, user_id=user_id, chat_id=chat_id)

    view = None
    if canonical_id is None:
        text = _MODELS_REOPEN_TEXT
    else:
        try:
            view = await asyncio.to_thread(registry.select, canonical_id)
        except ModelRegistryError as exc:
            if exc.code == "persistence_failed":
                text = _MODELS_SAVE_FAILED_TEXT
            elif exc.code in ("malformed_selector", "unknown_connection", "model_not_found", "connection_changed"):
                text = _MODELS_REOPEN_TEXT
            else:
                _log_class_only("model selection was rejected by the registry", exc)
                text = _MODELS_SELECT_FAILED_TEXT
        except Exception as exc:
            _log_class_only("model selection raised an unexpected error", exc)
            text = _MODELS_SELECT_FAILED_TEXT

    if view is not None:
        record = next((m for m in view.models if m.id == canonical_id), None)
        name = record.display_name[:80] if record is not None else canonical_id
        text = (
            f"✅ Switched to <b>{html.escape(name)}</b>"
            f" (<code>{html.escape(canonical_id[:120])}</code>)\n"
            f"<i>Takes effect from your next message; work already running keeps its current model.</i>"
        )

    await _ack_query(query)
    async with gate.lock:
        if not gate.may_apply(ticket):
            return  # a later refresh or selection already replaced this message
        try:
            await query.edit_message_text(text, parse_mode=ParseMode.HTML)
        except Exception as exc:
            _log_ui_failure("Model selection message edit failed", exc)
            return
        gate.applied(ticket)
        message_id = _callback_message_id(update)
        if chat_id is not None and message_id is not None:
            browse_store(iface).release_message(chat_id, message_id)


@_require_cb_auth
async def cb_mode_switch(iface: "TelegramInterface", update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle creativity-mode switch button presses."""
    query = update.callback_query
    await _ack_query(query)
    new_mode = query.data.split(":", 1)[1]

    if new_mode not in _MODE_DESCRIPTIONS:
        text = f"❌ Unknown mode <code>{html.escape(new_mode)}</code>."
    else:
        _apply_mode(iface, new_mode)
        text = (
            f"🎭 <b>Mode: {html.escape(new_mode)}</b>\n"
            f"<i>{html.escape(_MODE_DESCRIPTIONS[new_mode])}</i>\n"
            f"<i>Takes effect from your next task.</i>"
        )

    try:
        await query.edit_message_text(text, parse_mode=ParseMode.HTML)
    except Exception as exc:  # noqa: BLE001 - best-effort Telegram UI call
        _log_ui_failure("Mode switch message edit failed", exc)


@_require_cb_auth
async def cb_deferred(iface: "TelegramInterface", update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle Run / Discard buttons for a deferred agent message.

    Callback data format:
      deferred_run:<token>
      deferred_discard:<token>

    The token is a per-message random hex string that uniquely identifies the
    deferred entry in iface._deferred_messages.  Using a token instead of
    user_id ensures that an old button cannot accidentally run a newer deferred
    item that has since replaced the one the prompt was sent for: when a newer
    message replaces an older deferred item, the older token is removed, so its
    stale button resolves to "expired".

    Rejected presses (unauthorized user, or a different owner) are answered with
    a private callback alert and never edit the shared prompt message, so they
    cannot destroy the real operator's Run/Discard controls.

    To guard against the operator pressing the button simultaneously from two
    Telegram clients (mobile + desktop), the deferred entry is popped from
    iface._deferred_messages atomically — before any await — so only one
    callback invocation can win the pop; the second sees None and reports
    "expired".
    """
    query = update.callback_query

    data = query.data  # "deferred_run:<token>" or "deferred_discard:<token>"
    parts = data.split(":", 1)
    if len(parts) != 2:
        await _ack_query(query)
        return

    action, token = parts

    caller = query.from_user
    caller_id = caller.id if caller else None

    # Ownership check — purely synchronous, no awaits.
    # Peek at the entry to verify the caller is the owner before touching state.
    peeked = iface._deferred_messages.get(token)
    if peeked is not None and caller_id != peeked.user_id:
        try:
            await query.answer("⛔ This is not your deferred message.", show_alert=True)
        except Exception as exc:  # noqa: BLE001 - best-effort Telegram UI call
            _log_ui_failure("Deferred owner-mismatch answer failed", exc)
        return

    # Atomically consume the entry **before** any await so that concurrent
    # callback presses from multiple Telegram clients for the same account
    # (same user_id) cannot both see a non-None deferred and both execute
    # the action.  asyncio is single-threaded but yields at every await, so
    # the pop must happen before the first yield to be atomic.
    # Whichever callback invocation pops first wins; the second gets None and
    # will report "expired" below.
    deferred = iface._deferred_messages.pop(token, None)
    if deferred is not None:
        if iface._current_deferred_token.get(deferred.user_id) == token:
            iface._current_deferred_token.pop(deferred.user_id, None)

    # Dismiss the button spinner now that state has been atomically committed.
    await _ack_query(query)

    if action == "deferred_discard" or deferred is None:
        try:
            await query.edit_message_text(
                "🗑 <b>Deferred message discarded.</b>" if deferred is not None else "⚠️ Deferred message expired.",
                parse_mode=ParseMode.HTML,
            )
        except Exception as exc:  # noqa: BLE001 - best-effort Telegram UI call
            _log_ui_failure("Deferred discard message edit failed", exc)
        return

    # action == "deferred_run"
    try:
        await query.edit_message_text(
            "▶️ <b>Running deferred message…</b>",
            parse_mode=ParseMode.HTML,
        )
    except Exception as exc:  # noqa: BLE001 - best-effort Telegram UI call
        _log_ui_failure("Deferred run message edit failed", exc)

    # Re-use the original source_message as the effective message so progress
    # replies thread correctly beneath it.  Build a minimal Update-like wrapper
    # that _run_agent_task can use.
    #
    # We re-enter _run_agent_task, which applies ordinary shared-session
    # admission.  If the session is busy again, the run is deferred again under
    # a new token; the consumed token stays expired.
    class _FakeUpdate:
        """Minimal Update stand-in that provides just what _run_agent_task needs."""
        def __init__(self, message, uid):
            self.effective_message = message
            self.effective_chat = message.chat if hasattr(message, "chat") else message
            self.effective_user = type("_U", (), {"id": uid})()

    fake_update = _FakeUpdate(deferred.source_message, deferred.user_id)
    await iface._run_agent_task(fake_update, ctx, deferred.task_text, deferred.images or None)


@_require_cb_auth
async def cb_subagent_confirm(iface: "TelegramInterface", update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle Approve / Till /reset / Deny buttons for headless sub-agent sensitive file operations.

    Callback data format:
      subconfirm_yes:<token>
      subconfirm_till_reset:<token>
      subconfirm_no:<token>

    Authorization and same-operator double-press safety mirror cb_deferred:
    - Unauthorized presses get a private alert and do not edit the prompt.
    - The signal method atomically pops the event, so a double-press from
      two Telegram clients (same user_id) only signals once; the second press
      receives an "already resolved" alert.
    """
    query = update.callback_query

    data = query.data  # "subconfirm_yes:<token>" | "subconfirm_no:<token>" | "subconfirm_till_reset:<token>"
    parts = data.split(":", 2)
    if len(parts) < 2:
        await _ack_query(query)
        return

    action = parts[0]
    token = parts[1]
    approved = action != "subconfirm_no"
    is_session = action == "subconfirm_till_reset"

    # Access the shared BuiltinExecutor and depth-0 coordinator through the agent.
    builtin = getattr(getattr(iface, "agent", None), "builtin_executor", None)
    coordinator = getattr(getattr(iface, "agent", None), "_confirmation", None)

    if builtin is None or coordinator is None:
        try:
            await query.answer("⚠️ Executor/coordinator not available.", show_alert=True)
        except Exception as exc:  # noqa: BLE001 - best-effort Telegram UI call
            _log_ui_failure("Sub-agent confirm unavailable answer failed", exc)
        return

    def _record_grants() -> None:
        """Record approval grants; run only when a live waiter consumes the approval."""
        try:
            entry = builtin._pending.get(token)
            tool_name = entry[0] if entry else ""
            # single-key dict reads are GIL-atomic; staged entries are never re-keyed
            zone_paths = builtin._pending_confirmations.zone_paths(token)
            if tool_name and zone_paths:
                from confirmation import GrantLifetime

                lifetime = GrantLifetime.SESSION if is_session else GrantLifetime.PROMPT
                # Session grants are created scope-free: per the approval-grants
                # spec, "Till /reset" consent is session-wide (covers the main
                # agent and every sub-agent). Prompt grants keep the staged
                # sub-agent run scope and expire with that run.
                scope_owner = (
                    None if is_session else builtin._pending_confirmations.scope(token)
                )
                for zone_path in zone_paths:
                    coordinator.grant_ledger.add(
                        tool_name, os.path.dirname(zone_path), lifetime,
                        scope_owner=scope_owner,
                    )
        except Exception as exc:
            _log_ui_failure(
                "Sub-agent confirmation grant bookkeeping failed",
                exc,
                level=logging.WARNING,
                token=token[:8],
                exc_info=True,
            )

    # Atomically signal the coordinator. Returns False if the token was already
    # resolved or expired (double-press / stale button) or the waiting child was
    # cancelled. Grants are recorded before the waiter is released (the woken
    # operation may rely on them) and never for a cancelled operation.
    signalled = coordinator.signal_headless_confirmation(
        token, approved, on_approved=_record_grants,
    )

    await _ack_query(query)

    if not signalled:
        try:
            await query.edit_message_text(
                "⚠️ Sub-agent confirmation already resolved or expired.",
                parse_mode=ParseMode.HTML,
            )
        except Exception as exc:  # noqa: BLE001 - best-effort Telegram UI call
            _log_ui_failure("Sub-agent confirm resolved message edit failed", exc)
        return

    if approved:
        if is_session:
            result_text = "✅✅ Approved until /reset — executing…"
        else:
            result_text = "✅ Approved for this run — executing…"
    else:
        result_text = "❌ Denied."
    try:
        await query.edit_message_text(
            f"🤖 <b>Sub-agent confirmation</b>\n\n{result_text}",
            parse_mode=ParseMode.HTML,
        )
    except Exception as exc:  # noqa: BLE001 - best-effort Telegram UI call
        _log_ui_failure("Sub-agent confirm message edit failed", exc)


@_require_cb_auth
async def cb_job_details(iface: "TelegramInterface", update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Deliver a retained scheduled-run result requested via a Details button.

    Callback data is ``jobdetails:<execution-id>``.  The result is read straight
    from the scheduler's retained history and sent as plain text when it fits in
    one Telegram message, otherwise as a complete UTF-8 document.  The operator
    agent, its prompts and its memory are never involved.  Unknown, expired or
    legacy IDs get an "unavailable" alert.
    """
    from telegram_formatter import (
        DETAILS_CALLBACK_PREFIX,
        TELEGRAM_RENDERED_LIMIT,
        format_result_document,
    )

    query = update.callback_query
    run_id = (query.data or "").removeprefix(DETAILS_CALLBACK_PREFIX)
    scheduler = getattr(iface, "scheduler", None)
    execution_log = getattr(scheduler, "execution_log", None)
    record = (
        await asyncio.to_thread(execution_log.get_result, run_id)
        if execution_log is not None and run_id
        else None
    )

    if record is None:
        try:
            await query.answer(
                "⚠️ Result unavailable — it has expired or was not retained.",
                show_alert=True,
            )
        except Exception as exc:
            _log_ui_failure("Job details answer failed", exc, level=logging.WARNING)
        return

    await _ack_query(query)
    result = record.get("result") or ""
    if len(result) <= TELEGRAM_RENDERED_LIMIT:
        await query.message.reply_text(result)
        return

    buf = io.BytesIO(format_result_document(record))
    buf.name = f"{run_id}.txt"
    await query.message.reply_document(
        document=buf,
        filename=buf.name,
        caption=f"Full result for {run_id}",
    )


@_require_cb_auth
async def cb_oauth_cancel(iface: "TelegramInterface", update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle the Cancel button on an in-flight OAuth authorization prompt.

    The button always sends the constant ``oauth_cancel:`` (no state appended).
    Any trailing field after ``:`` is extracted only for logging; the MCP manager
    is always signalled unconditionally because only one interactive OAuth flow
    may run at a time.
    """
    query = update.callback_query
    data = query.data or ""
    parts = data.split(":", 1)
    state = parts[1] if len(parts) > 1 else ""
    logger.info("OAuth cancel callback: state=%s", state[:8])

    result = None
    if getattr(iface, "mcp_manager", None):
        result = iface.mcp_manager.cancel_oauth_flow()

    if result and not result.get("success"):
        try:
            await query.answer(
                html.escape(result.get("error", "Unable to cancel OAuth flow.")),
                show_alert=True,
            )
        except Exception as exc:  # noqa: BLE001 - best-effort Telegram UI call
            _log_ui_failure("OAuth cancel error answer failed", exc)
        return

    try:
        await query.answer("OAuth flow cancelled.", show_alert=True)
    except Exception as exc:  # noqa: BLE001 - best-effort Telegram UI call
        _log_ui_failure("OAuth cancel answer failed", exc)

    try:
        await query.edit_message_reply_markup(reply_markup=None)
    except Exception as exc:
        _log_ui_failure("OAuth cancel reply markup removal failed", exc)
