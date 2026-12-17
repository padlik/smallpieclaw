"""Shared-session admission and deferred-offer tests for Telegram operations.

/reset and /compress reject while the interactive session gate (shared by all
authorized aliases) is held, run exactly once under the gate when idle, and
deliver deferred offers after releasing it — the same handoff
``_run_agent_task`` performs — so a message that arrives during a command is
not stranded.  Later sections cover cross-alias admission, controls outside
admission, and session ownership through waiter cancellation.
"""

import asyncio
import threading
from unittest.mock import AsyncMock, MagicMock

import pytest

from telegram_commands import cmd_compress, cmd_reset, cmd_resume
from telegram_interface import TelegramInterface
from tests.telegram_runner_helpers import (
    BARRIER_TIMEOUT,
    RESUME_BUSY,
    SESSION_BUSY,
    bind_session_admission,
    drain_flush_tasks,
    make_ctx,
    make_deferred,
    make_real_iface,
    make_update,
    offered_token,
    pause_replies,
    start_paused_turn,
)


def make_authorized_command_inputs(args=None):
    """Return an authorized lightweight interface, update, and context."""
    iface = MagicMock()
    iface._is_authorized.return_value = True
    bind_session_admission(iface)
    iface.agent_reset_fn = MagicMock(return_value="Reset done")
    iface.agent_compress_fn = MagicMock(return_value="Compress done")
    iface._safe_edit = AsyncMock()
    iface._current_deferred_token = {}
    iface._deferred_messages = {}
    iface._send_deferred_prompt = AsyncMock()
    iface._dispatch_admitted_turn = AsyncMock()
    iface._run_agent_task = TelegramInterface._run_agent_task.__get__(iface)
    user = MagicMock(id=42)
    message = MagicMock(reply_text=AsyncMock(return_value=MagicMock()))
    update = MagicMock(effective_user=user, effective_message=message)
    ctx = MagicMock(args=[] if args is None else args)
    return iface, update, ctx


@pytest.mark.parametrize(
    ("command", "args", "callback_name"),
    [
        (cmd_reset, [], "agent_reset_fn"),
        (cmd_reset, ["discard"], "agent_reset_fn"),
        (cmd_compress, [], "agent_compress_fn"),
    ],
)
@pytest.mark.asyncio
async def test_busy_command_does_not_mutate_context(command, args, callback_name):
    iface, update, ctx = make_authorized_command_inputs(args)
    async with iface._session_gate:
        await command(iface, update, ctx)
    getattr(iface, callback_name).assert_not_called()
    iface._safe_edit.assert_not_awaited()
    iface._send_deferred_prompt.assert_not_awaited()
    assert "busy" in update.effective_message.reply_text.call_args.args[0].lower()


@pytest.mark.parametrize(
    ("command", "args", "callback_name", "expected_save"),
    [
        (cmd_reset, [], "agent_reset_fn", True),
        (cmd_reset, ["discard"], "agent_reset_fn", False),
        (cmd_compress, [], "agent_compress_fn", None),
    ],
)
@pytest.mark.asyncio
async def test_idle_command_runs_once_and_releases_gate(
    command, args, callback_name, expected_save,
):
    iface, update, ctx = make_authorized_command_inputs(args)
    await command(iface, update, ctx)
    callback = getattr(iface, callback_name)
    if expected_save is None:
        callback.assert_called_once_with()
    else:
        callback.assert_called_once_with(save=expected_save)
    assert not iface._session_gate.locked()
    iface._safe_edit.assert_awaited_once()


@pytest.mark.parametrize(
    ("command", "args", "callback_name"),
    [
        (cmd_reset, [], "agent_reset_fn"),
        (cmd_reset, ["discard"], "agent_reset_fn"),
        (cmd_compress, [], "agent_compress_fn"),
    ],
)
@pytest.mark.asyncio
async def test_worker_runs_while_session_gate_is_held(command, args, callback_name):
    """The worker callback must execute while the session gate is held.

    Instruments the real callback (dispatched through ``run_in_executor``) to
    record ``_session_busy()`` at the moment it runs.  If the worker were
    hoisted out of the admitted session this observation would be ``False``
    and the test would fail, guarding against a regression the
    status-reply-paused concurrency test cannot catch.
    """
    iface, update, ctx = make_authorized_command_inputs(args)
    gate = iface._session_gate
    observed: dict[str, bool] = {}

    def record(*a, **k):
        observed["locked"] = iface._session_busy()
        return "worker done"

    setattr(iface, callback_name, MagicMock(side_effect=record))
    await command(iface, update, ctx)
    assert observed["locked"] is True
    assert not gate.locked()


@pytest.mark.parametrize(
    ("command", "callback_name", "fallback_fragment"),
    [
        (cmd_reset, "agent_reset_fn", "cleared"),
        (cmd_compress, "agent_compress_fn", "not available"),
    ],
)
@pytest.mark.asyncio
async def test_idle_command_without_callback_shows_fallback(
    command, callback_name, fallback_fragment,
):
    iface, update, ctx = make_authorized_command_inputs()
    setattr(iface, callback_name, None)
    await command(iface, update, ctx)
    iface._safe_edit.assert_awaited_once()
    assert fallback_fragment in iface._safe_edit.await_args.args[1].lower()
    assert not iface._session_gate.locked()


@pytest.mark.parametrize("command", [cmd_reset, cmd_compress])
@pytest.mark.asyncio
async def test_unauthorized_command_does_not_touch_gate_or_worker(command):
    iface, update, ctx = make_authorized_command_inputs()
    iface._is_authorized.return_value = False
    iface._send_unauthorized = AsyncMock()
    await command(iface, update, ctx)
    iface._send_unauthorized.assert_awaited_once()
    assert not iface._session_gate.locked()
    iface._send_deferred_prompt.assert_not_awaited()
    iface.agent_reset_fn.assert_not_called()
    iface.agent_compress_fn.assert_not_called()


@pytest.mark.parametrize("command", [cmd_reset, cmd_compress])
@pytest.mark.asyncio
async def test_message_during_command_is_deferred_and_offered_after_release(command):
    iface, update, ctx = make_authorized_command_inputs()
    entered = asyncio.Event()
    release = asyncio.Event()

    async def pause_status(*args, **kwargs):
        entered.set()
        await asyncio.wait_for(release.wait(), BARRIER_TIMEOUT)
        return MagicMock()

    update.effective_message.reply_text.side_effect = pause_status
    command_task = asyncio.create_task(command(iface, update, ctx))
    try:
        await asyncio.wait_for(entered.wait(), timeout=1)
        assert iface._session_gate.locked()
        message_update = MagicMock(
            effective_user=MagicMock(id=42),
            effective_message=MagicMock(reply_text=AsyncMock()),
        )
        await iface._run_agent_task(message_update, ctx, "new task")
        token = iface._current_deferred_token[42]
        deferred = iface._deferred_messages[token]
        iface._dispatch_admitted_turn.assert_not_awaited()
        assert "busy" in message_update.effective_message.reply_text.call_args.args[0].lower()
    finally:
        release.set()
        await asyncio.wait_for(command_task, BARRIER_TIMEOUT)
    assert not iface._session_gate.locked()
    iface._send_deferred_prompt.assert_awaited_once_with(deferred)


@pytest.mark.parametrize(
    ("command", "args", "callback_name", "expected_status"),
    [
        (cmd_reset, [], "agent_reset_fn", "❌ Reset failed."),
        (cmd_reset, ["discard"], "agent_reset_fn", "❌ Reset failed."),
        (cmd_compress, [], "agent_compress_fn", "❌ Compression failed."),
    ],
)
@pytest.mark.asyncio
async def test_worker_failure_propagates_after_deferred_prompt(
    command, args, callback_name, expected_status,
):
    iface, update, ctx = make_authorized_command_inputs(args)
    error = RuntimeError("worker failed secret detail")
    getattr(iface, callback_name).side_effect = error
    status_msg = update.effective_message.reply_text.return_value
    deferred = MagicMock(user_id=42)
    token = "seeded-token"
    iface._deferred_messages[token] = deferred
    iface._current_deferred_token[42] = token
    iface._pending_offers.append(token)

    with pytest.raises(RuntimeError) as raised:
        await command(iface, update, ctx)

    assert raised.value is error
    iface._safe_edit.assert_awaited_once_with(status_msg, expected_status)
    assert "secret detail" not in iface._safe_edit.await_args.args[1]
    update.effective_message.reply_text.assert_awaited_once()
    iface._send_deferred_prompt.assert_awaited_once_with(deferred)
    assert not iface._session_gate.locked()


# ---------------------------------------------------------------------------
# Shared session admission across aliases (fix-resume-admission 2.1)
# ---------------------------------------------------------------------------


def _session_iface():
    iface = make_real_iface({42, 7})
    iface.agent_reset_fn = MagicMock(return_value="Reset done")
    iface.agent_compress_fn = MagicMock(return_value="Compress done")
    return iface


@pytest.mark.parametrize("command", [cmd_reset, cmd_compress])
@pytest.mark.asyncio
async def test_command_from_another_alias_is_busy_during_a_turn(command):
    iface = _session_iface()
    pending = make_deferred(iface, 42, "waiting")
    task, release = await start_paused_turn(iface, 42, "first")
    other = make_update(7)
    await command(iface, other, make_ctx())
    assert [c.args[0] for c in other.effective_message.reply_text.call_args_list] == [SESSION_BUSY]
    assert iface._pending_offers == [pending]  # a busy refusal never drains offers
    release.set()
    await asyncio.wait_for(task, BARRIER_TIMEOUT)
    await drain_flush_tasks(iface)
    iface.agent_reset_fn.assert_not_called()
    iface.agent_compress_fn.assert_not_called()
    assert offered_token(iface._deferred_messages[pending].source_message) == pending


@pytest.mark.parametrize(("first", "second"), [
    (cmd_reset, cmd_compress), (cmd_compress, cmd_reset), (cmd_reset, cmd_reset),
])
@pytest.mark.asyncio
async def test_command_from_another_alias_is_busy_during_a_command(first, second):
    iface = _session_iface()
    owner = make_update(42)
    reached, release = pause_replies(owner, "")
    task = asyncio.create_task(first(iface, owner, make_ctx()))
    await asyncio.wait_for(reached.wait(), BARRIER_TIMEOUT)
    other = make_update(7)
    await second(iface, other, make_ctx())
    text_update = make_update(7, "text")
    await iface._run_agent_task(text_update, make_ctx(), "text")
    resume_update = make_update(7)
    iface.agent = MagicMock()
    iface.agent.checkpoint_store.list_eligible.return_value = [{
        "trace_id": "r-a", "user_goal": "g", "step": 1, "max_steps": 2, "error_info": {},
    }]
    await cmd_resume(iface, resume_update, make_ctx())
    release.set()
    await asyncio.wait_for(task, BARRIER_TIMEOUT)
    assert [c.args[0] for c in other.effective_message.reply_text.call_args_list] == [SESSION_BUSY]
    assert resume_update.effective_message.reply_text.call_args_list[0].args[0] == RESUME_BUSY
    iface.agent_handler.assert_not_called()
    total = iface.agent_reset_fn.call_count + iface.agent_compress_fn.call_count
    assert total == 1
    token = iface._current_deferred_token[7]
    assert offered_token(text_update.effective_message) == token


@pytest.mark.parametrize("command", [cmd_reset, cmd_compress])
@pytest.mark.parametrize("fails", [False, True])
@pytest.mark.asyncio
async def test_offers_reach_each_sender_after_command(command, fails):
    iface = _session_iface()
    if fails:
        iface.agent_reset_fn.side_effect = RuntimeError("x")
        iface.agent_compress_fn.side_effect = RuntimeError("x")
    owner = make_update(42)
    reached, release = pause_replies(owner, "")
    task = asyncio.create_task(command(iface, owner, make_ctx()))
    await asyncio.wait_for(reached.wait(), BARRIER_TIMEOUT)
    u7, u42 = make_update(7, "a"), make_update(42, "b")
    await iface._run_agent_task(u7, make_ctx(), "a")
    await iface._run_agent_task(u42, make_ctx(), "b")
    release.set()
    if fails:
        with pytest.raises(RuntimeError):
            await asyncio.wait_for(task, BARRIER_TIMEOUT)
    else:
        await asyncio.wait_for(task, BARRIER_TIMEOUT)
    iface.agent_handler.assert_not_called()
    assert offered_token(u7.effective_message) == iface._current_deferred_token[7]
    assert offered_token(u42.effective_message) == iface._current_deferred_token[42]
    assert iface._pending_offers == []
    assert not iface._session_gate.locked()


# ---------------------------------------------------------------------------
# Controls outside admission; admission never waits (review M1/M2)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_stop_and_confirmation_complete_while_session_is_held():
    from telegram_callbacks import cb_confirm
    from telegram_commands import cmd_stop

    iface = _session_iface()
    iface.agent = MagicMock()
    iface.agent.builtin_executor = None
    task, release = await start_paused_turn(iface, 42, "first")
    gate = iface._session_gate
    try:
        await asyncio.wait_for(cmd_stop(iface, make_update(7), make_ctx()), 1.0)
        assert gate.locked()
        iface.agent.cancel.assert_called_once_with()
        confirm = MagicMock()
        confirm.callback_query.data = "confirm_yes:tok123"
        confirm.callback_query.from_user = MagicMock(id=7)
        confirm.callback_query.answer = AsyncMock()
        confirm.callback_query.edit_message_text = AsyncMock()
        confirm.effective_user = MagicMock(id=7)
        await asyncio.wait_for(cb_confirm(iface, confirm, make_ctx()), 1.0)
        assert gate.locked()
        iface.agent.resume.assert_called_once_with("tok123", True)
    finally:
        release.set()
        await asyncio.wait_for(task, BARRIER_TIMEOUT)
        await drain_flush_tasks(iface)


@pytest.mark.asyncio
async def test_admitted_session_fails_fast_when_gate_already_held():
    iface = _session_iface()
    async with iface._session_gate:
        with pytest.raises(RuntimeError):
            async with asyncio.timeout(BARRIER_TIMEOUT):
                async with iface._admitted_session():
                    pytest.fail("entered a held session")
    assert iface._pending_offers == []


def test_production_busy_texts_match_pinned_user_visible_literals():
    from telegram_commands import RESUME_BUSY_TEXT, SESSION_BUSY_TEXT

    assert (RESUME_BUSY_TEXT, SESSION_BUSY_TEXT) == (RESUME_BUSY, SESSION_BUSY)


# ---------------------------------------------------------------------------
# Session ownership through cancellation (fix-resume-admission 3.1)
#
# Workers run in the default executor and block on threading events; every
# wait is bounded.  Cancelling the Telegram waiter must not admit a second
# worker before the first worker and its cleanup finish.
# ---------------------------------------------------------------------------

class _BlockingWorker:
    """A recording worker that blocks its first call until released."""

    def __init__(self, result: str = "done", error: Exception | None = None) -> None:
        self.entered = threading.Event()
        self.go = threading.Event()
        self.calls: list[tuple] = []
        self.result = result
        self.error = error

    def __call__(self, *args, **kwargs):
        self.calls.append(args)
        if len(self.calls) == 1:
            self.entered.set()
            assert self.go.wait(BARRIER_TIMEOUT), "worker barrier not released"
            if self.error is not None:
                raise self.error
        return self.result

    async def wait_entered(self) -> None:
        assert await asyncio.to_thread(self.entered.wait, BARRIER_TIMEOUT)


def _counting_turns(iface):
    counts = {"begin": 0, "end": 0}
    begin, end = iface._begin_turn, iface._end_turn

    async def counted_begin():
        await begin()
        counts["begin"] += 1

    async def counted_end():
        counts["end"] += 1
        await end()

    iface._begin_turn, iface._end_turn = counted_begin, counted_end
    return counts


async def _cancel_waiter(task, times: int) -> None:
    """Cancel ``task`` ``times`` times, yielding so each reaches the waiter."""
    for _ in range(times):
        task.cancel()
        await asyncio.sleep(0)


async def _expect_cancelled(task) -> None:
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, BARRIER_TIMEOUT)


@pytest.mark.asyncio
@pytest.mark.parametrize("cancels", [1, 2])
async def test_cancel_after_dispatch_keeps_session_until_worker_and_cleanup_finish(cancels):
    iface = _session_iface()
    worker = _BlockingWorker()
    iface.agent_handler = worker
    iface._prompt_registry = MagicMock()
    counts = _counting_turns(iface)
    owner = make_update(42, "first")
    turn = asyncio.create_task(iface._run_agent_task(owner, make_ctx(), "first"))
    await worker.wait_entered()

    await _cancel_waiter(turn, cancels)
    assert iface._session_busy()
    late = make_update(7, "late")
    await iface._run_agent_task(late, make_ctx(), "late")
    assert len(worker.calls) == 1  # no second worker admitted early
    assert iface._pending_offers  # deferred, not run

    worker.go.set()
    await _expect_cancelled(turn)
    await drain_flush_tasks(iface)
    assert not iface._session_busy()
    assert counts == {"begin": 1, "end": 1} and iface._active_turns == 0
    replies = [c.args[0] for c in owner.effective_message.reply_text.call_args_list]
    assert replies.count("done") == 1  # result delivered once
    iface._prompt_registry.start.assert_called_once()
    iface._prompt_registry.finish.assert_called_once()
    assert offered_token(late.effective_message) == iface._current_deferred_token[7]
    # The gate is reusable afterwards.
    await iface._run_agent_task(make_update(7, "next"), make_ctx(), "next")
    assert [c[1] for c in worker.calls] == ["first", "next"]
    await drain_flush_tasks(iface)


@pytest.mark.asyncio
async def test_repeated_cancel_while_turn_cleanup_waits_still_ends_turn_once():
    iface = _session_iface()
    counts = _counting_turns(iface)
    cleanup_started, cleanup_go = asyncio.Event(), asyncio.Event()
    counted_end = iface._end_turn

    async def slow_end():
        cleanup_started.set()
        await asyncio.wait_for(cleanup_go.wait(), BARRIER_TIMEOUT)
        await counted_end()

    iface._end_turn = slow_end
    turn = asyncio.create_task(iface._run_agent_task(make_update(42), make_ctx(), "work"))
    await asyncio.wait_for(cleanup_started.wait(), BARRIER_TIMEOUT)
    for _ in range(2):
        turn.cancel()
        await asyncio.sleep(0)  # yield so the waiter observes the cancellation
    assert iface._session_busy() and not turn.done()
    late = make_update(7, "late")
    await iface._run_agent_task(late, make_ctx(), "late")
    assert iface.agent_handler.call_count == 1  # no second worker admitted early
    cleanup_go.set()
    await _expect_cancelled(turn)
    await drain_flush_tasks(iface)
    assert counts == {"begin": 1, "end": 1} and iface._active_turns == 0
    assert not iface._session_busy()
    assert offered_token(late.effective_message) == iface._current_deferred_token[7]


def _start_owner_turn(iface, owner, stage: str) -> asyncio.Task:
    """Start a turn paused at its "Processing" reply or resume announcement."""
    if stage == "processing":
        return asyncio.create_task(iface._run_agent_task(owner, make_ctx(), "first"))
    iface.agent = MagicMock()
    iface.agent.checkpoint_store.list_eligible.return_value = [{
        "trace_id": "r-aaaa0001", "user_goal": "first", "step": 1, "max_steps": 8,
        "error_info": {"type": "timeout", "retryable": True},
    }]
    return asyncio.create_task(cmd_resume(iface, owner, make_ctx()))


_PAUSE_PREFIX = {"processing": "🔄 Processing", "announcement": "💾 Resuming"}


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["processing", "announcement"])
async def test_cancel_before_dispatch_aborts_without_worker_and_offers_this_turn(stage):
    iface = _session_iface()
    counts = _counting_turns(iface)
    owner = make_update(42, "first")
    reached, _release = pause_replies(owner, _PAUSE_PREFIX[stage])
    turn = _start_owner_turn(iface, owner, stage)
    await asyncio.wait_for(reached.wait(), BARRIER_TIMEOUT)
    late = make_update(7, "late")
    await iface._run_agent_task(late, make_ctx(), "late")
    turn.cancel()
    await _expect_cancelled(turn)
    await drain_flush_tasks(iface)
    iface.agent_handler.assert_not_called()
    assert counts == {"begin": 1, "end": 1} and iface._active_turns == 0
    assert not iface._session_busy()
    assert offered_token(late.effective_message) == iface._current_deferred_token[7]
    assert iface._pending_offers == []


@pytest.mark.asyncio
async def test_cleanup_error_during_cancellation_is_logged_and_cancellation_wins():
    iface = _session_iface()
    iface._end_turn = AsyncMock(side_effect=RuntimeError("cleanup failed"))
    owner = make_update(42, "first")
    reached, _release = pause_replies(owner, "🔄 Processing")
    turn = asyncio.create_task(iface._run_agent_task(owner, make_ctx(), "first"))
    await asyncio.wait_for(reached.wait(), BARRIER_TIMEOUT)
    from structlog.testing import capture_logs

    with capture_logs() as logs:
        turn.cancel()
        await _expect_cancelled(turn)
    assert not iface._session_busy()
    logged = [r for r in logs if r.get("event") == "Turn cleanup failed while cancelling"]
    assert len(logged) == 1
    assert (logged[0]["error_type"], logged[0]["err"]) == ("RuntimeError", "cleanup failed")


@pytest.mark.asyncio
async def test_turn_cleanup_error_still_releases_and_detaches_offers():
    iface = _session_iface()
    pending = make_deferred(iface, 7, "waiting")
    iface._end_turn = AsyncMock(side_effect=RuntimeError("cleanup failed"))
    with pytest.raises(RuntimeError):
        await asyncio.wait_for(
            iface._run_agent_task(make_update(42), make_ctx(), "work"), BARRIER_TIMEOUT,
        )
    assert not iface._session_busy()
    assert iface._pending_offers == []
    assert offered_token(iface._deferred_messages[pending].source_message) == pending


_FAILURE_STATUS = {"agent_reset_fn": "❌ Reset failed.", "agent_compress_fn": "❌ Compression failed."}


@pytest.mark.parametrize(("command", "worker_attr"), [
    (cmd_reset, "agent_reset_fn"), (cmd_compress, "agent_compress_fn"),
])
@pytest.mark.parametrize("cancels", [1, 2])
@pytest.mark.parametrize("fails", [False, True], ids=["worker-ok", "worker-fails"])
@pytest.mark.asyncio
async def test_cancelled_session_command_keeps_gate_until_executor_worker_finishes(
    command, worker_attr, cancels, fails,
):
    iface = _session_iface()
    worker = _BlockingWorker("worker done", RuntimeError("worker failed") if fails else None)
    setattr(iface, worker_attr, worker)
    owner = make_update(42)
    status = owner.effective_message.reply_text.return_value
    task = asyncio.create_task(command(iface, owner, make_ctx()))
    await worker.wait_entered()
    await _cancel_waiter(task, cancels)
    other = make_update(7)
    await cmd_compress(iface, other, make_ctx())
    assert [c.args[0] for c in other.effective_message.reply_text.call_args_list] == [SESSION_BUSY]
    late = make_update(7, "late")
    await iface._run_agent_task(late, make_ctx(), "late")  # deferred during the command
    worker.go.set()
    await _expect_cancelled(task)
    assert len(worker.calls) == 1
    assert not iface._session_busy()
    iface.agent_handler.assert_not_called()
    # Best-effort status still reflects the worker outcome after cancellation.
    expected = _FAILURE_STATUS[worker_attr] if fails else "worker done"
    assert [c.args[0] for c in status.edit_text.call_args_list][-1:] == [expected]
    assert offered_token(late.effective_message) == iface._current_deferred_token[7]
    await cmd_compress(iface, make_update(7), make_ctx())  # gate reusable
    assert len(worker.calls) == (2 if worker_attr == "agent_compress_fn" else 1)
