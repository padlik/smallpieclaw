"""Tests for deferred-latest message handling in TelegramInterface.

These tests verify the concurrency serialization behavior directly on the
TelegramInterface state machine without instantiating a real bot or Telegram
app.  They exercise:
  - Second message while the shared session is busy → deferred storage (not double-run)
  - Deferred message replaced when a third message arrives
  - Run deferred → _dispatch_admitted_turn called exactly once
  - Discard deferred → _dispatch_admitted_turn not called; state cleaned up
  - Pre-pop bug: deferred entry persists in _deferred_messages until callback
  - Authorization: unauthorized presser cannot run/discard operator's task
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from telegram_callbacks import cb_deferred
from telegram_commands import cmd_resume
from tests.telegram_runner_helpers import (
    BARRIER_TIMEOUT,
    RESUME_BUSY,
    deferred_callback,
    drain_flush_tasks,
    make_ctx as _make_ctx,
    make_deferred as _make_deferred,
    make_real_iface,
    make_update as _make_update,
    offered_token,
    start_paused_turn,
)


def _make_iface():
    """Real interface with one authorized sender (42)."""
    return make_real_iface()


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

class TestDeferredMessageState:
    """Unit tests for shared-session admission and deferred state management."""

    def test_session_busy_reflects_the_one_shared_gate(self):
        iface = _make_iface()

        async def _run():
            assert not iface._session_busy()
            async with iface._session_gate:
                assert iface._session_busy()

        asyncio.run(_run())

    def test_deferred_messages_dict_initially_empty(self):
        iface = _make_iface()
        assert iface._deferred_messages == {}

    def test_second_arrival_stores_deferred_message(self):
        """When the lock is already held, the new message is stored as deferred."""
        iface = _make_iface()

        async def _run():
            update = _make_update(user_id=42, text="second message")
            ctx = _make_ctx()

            # Manually acquire the lock to simulate active run
            lock = iface._session_gate
            await lock.acquire()
            try:
                await iface._run_agent_task(update, ctx, "second message")
            finally:
                lock.release()

            # A deferred entry should exist, keyed by a token
            token = iface._current_deferred_token.get(42)
            assert token is not None
            deferred = iface._deferred_messages.get(token)
            assert deferred is not None
            assert deferred.task_text == "second message"
            assert deferred.user_id == 42
            assert deferred.token == token

        asyncio.run(_run())

    def test_third_message_replaces_deferred(self):
        """The most-recent deferred message overwrites an older pending one."""
        iface = _make_iface()

        async def _run():
            update2 = _make_update(42, "second")
            update3 = _make_update(42, "third")
            ctx = _make_ctx()

            lock = iface._session_gate
            await lock.acquire()
            try:
                await iface._run_agent_task(update2, ctx, "second")
                await iface._run_agent_task(update3, ctx, "third")
            finally:
                lock.release()

            # Latest token points at the third message
            token = iface._current_deferred_token.get(42)
            assert token is not None
            deferred = iface._deferred_messages.get(token)
            assert deferred is not None
            assert deferred.task_text == "third"

        asyncio.run(_run())

    def test_no_deferred_message_when_lock_is_free(self):
        """When the agent is not running, no deferred message is stored."""
        iface = _make_iface()

        async def _run():
            update = _make_update(42, "normal task")
            ctx = _make_ctx()
            # Patch inner locked runner so we don't need a real agent
            iface._dispatch_admitted_turn = AsyncMock()
            await iface._run_agent_task(update, ctx, "normal task")
            assert len(iface._deferred_messages) == 0
            assert 42 not in iface._current_deferred_token

        asyncio.run(_run())

    def test_deferred_entry_persists_until_callback(self):
        """Deferred entry stays in _deferred_messages until cb_deferred acts (not pre-popped)."""
        iface = _make_iface()

        async def _run():
            update = _make_update(42, "current task")
            ctx = _make_ctx()

            source_msg = MagicMock()
            source_msg.chat = MagicMock()
            source_msg.reply_text = AsyncMock()

            # Populate a deferred entry as if the busy path ran
            token = _make_deferred(iface, user_id=42, text="pending task")

            # Mock the locked runner so no real agent runs
            iface._dispatch_admitted_turn = AsyncMock()
            await iface._run_agent_task(update, ctx, "current task")

            # After task the prompt is sent but entry must STILL be in the dict
            # (it is only removed when the operator presses Run or Discard)
            assert token in iface._deferred_messages

        asyncio.run(_run())

    def test_deferred_message_cleared_after_run_callback(self):
        """Deferred message is consumed (popped) when Run is triggered via cb_deferred."""
        iface = _make_iface()
        token = _make_deferred(iface, user_id=42, text="deferred task")

        async def _run():
            iface._run_agent_task = AsyncMock()
            from telegram_callbacks import cb_deferred
            update = MagicMock()
            update.callback_query = MagicMock()
            update.callback_query.data = f"deferred_run:{token}"
            update.callback_query.answer = AsyncMock()
            update.callback_query.edit_message_text = AsyncMock()
            update.callback_query.from_user = MagicMock()
            update.callback_query.from_user.id = 42
            ctx = _make_ctx()
            await cb_deferred(iface, update, ctx)

        asyncio.run(_run())
        # After run callback, the deferred entry must be consumed
        assert token not in iface._deferred_messages

    def test_deferred_message_cleared_on_discard(self):
        """Deferred message is consumed when Discard is pressed."""
        iface = _make_iface()
        token = _make_deferred(iface, user_id=42, text="stale message")

        async def _run():
            from telegram_callbacks import cb_deferred
            update = MagicMock()
            update.callback_query = MagicMock()
            update.callback_query.data = f"deferred_discard:{token}"
            update.callback_query.answer = AsyncMock()
            update.callback_query.edit_message_text = AsyncMock()
            update.callback_query.from_user = MagicMock()
            update.callback_query.from_user.id = 42
            ctx = _make_ctx()
            await cb_deferred(iface, update, ctx)

        asyncio.run(_run())
        assert token not in iface._deferred_messages

    def test_unauthorized_presser_cannot_run_deferred(self):
        """An unauthorized user pressing Run is rejected via alert; entry preserved, prompt untouched."""
        iface = _make_iface()
        token = _make_deferred(iface, user_id=42, text="operator task")

        async def _run():
            iface._run_agent_task = AsyncMock()
            from telegram_callbacks import cb_deferred
            update = MagicMock()
            update.callback_query = MagicMock()
            update.callback_query.data = f"deferred_run:{token}"
            update.callback_query.answer = AsyncMock()
            update.callback_query.edit_message_text = AsyncMock()
            # Unauthorized user (not in allowed_ids)
            update.callback_query.from_user = MagicMock()
            update.callback_query.from_user.id = 999
            ctx = _make_ctx()
            await cb_deferred(iface, update, ctx)
            # Rejection must use a private alert, not edit the shared prompt
            update.callback_query.answer.assert_awaited_once()
            assert update.callback_query.answer.call_args.kwargs.get("show_alert") is True
            update.callback_query.edit_message_text.assert_not_called()
            iface._run_agent_task.assert_not_called()

        asyncio.run(_run())
        # Entry must still be present; unauthorized presser cannot pop it
        assert token in iface._deferred_messages

    def test_wrong_owner_cannot_run_deferred(self):
        """An authorized user who is not the owner is rejected via alert; entry preserved."""
        iface = _make_iface()
        iface.allowed_ids = {42, 7}  # 7 is also authorized but not the owner
        token = _make_deferred(iface, user_id=42, text="operator task")

        async def _run():
            iface._run_agent_task = AsyncMock()
            from telegram_callbacks import cb_deferred
            update = MagicMock()
            update.callback_query = MagicMock()
            update.callback_query.data = f"deferred_run:{token}"
            update.callback_query.answer = AsyncMock()
            update.callback_query.edit_message_text = AsyncMock()
            update.callback_query.from_user = MagicMock()
            update.callback_query.from_user.id = 7
            ctx = _make_ctx()
            await cb_deferred(iface, update, ctx)
            update.callback_query.answer.assert_awaited_once()
            assert update.callback_query.answer.call_args.kwargs.get("show_alert") is True
            update.callback_query.edit_message_text.assert_not_called()
            iface._run_agent_task.assert_not_called()

        asyncio.run(_run())
        assert token in iface._deferred_messages

    def test_busy_reply_sent_to_user(self):
        """When the agent is busy, a 'busy' reply is sent immediately."""
        iface = _make_iface()

        async def _run():
            update = _make_update(42, "busy test")
            ctx = _make_ctx()

            lock = iface._session_gate
            await lock.acquire()
            try:
                await iface._run_agent_task(update, ctx, "busy test")
            finally:
                lock.release()

            # reply_text should have been called with the busy message
            update.effective_message.reply_text.assert_called_once()
            call_text = update.effective_message.reply_text.call_args[0][0]
            assert "busy" in call_text.lower() or "deferred" in call_text.lower()

        asyncio.run(_run())

    def test_deferred_prompt_sent_after_task_completes(self):
        """After a task ends, a Run/Discard prompt is sent for any pending item."""
        iface = _make_iface()

        # Pre-populate a deferred message via helper (creates token correctly)
        token = _make_deferred(iface, user_id=42, text="deferred task")
        source_msg = iface._deferred_messages[token].source_message

        async def _run():
            update = _make_update(42, "current task")
            ctx = _make_ctx()
            iface._dispatch_admitted_turn = AsyncMock()
            await iface._run_agent_task(update, ctx, "current task")

        asyncio.run(_run())
        # The deferred prompt should have been sent to the deferred source message
        source_msg.reply_text.assert_called_once()
        call_kwargs = source_msg.reply_text.call_args
        # Should contain Run and Discard buttons (reply_markup present)
        assert call_kwargs.kwargs.get("reply_markup") is not None

    def test_old_button_does_not_run_newer_deferred(self):
        """A replaced (stale) Run button resolves to 'expired' and does NOT run anything."""
        iface = _make_iface()

        ran = []

        async def _run():
            async def fake_run(update, ctx, text, images=None):
                ran.append(text)

            ctx = _make_ctx()

            # Hold the lock so both messages are deferred (not executed).
            lock = iface._session_gate
            await lock.acquire()
            try:
                update_old = _make_update(42, "old task")
                update_new = _make_update(42, "new task")
                await iface._run_agent_task(update_old, ctx, "old task")
                old_token = iface._current_deferred_token[42]
                # Second deferred message replaces the first.
                await iface._run_agent_task(update_new, ctx, "new task")
                new_token = iface._current_deferred_token[42]
            finally:
                lock.release()

            assert old_token != new_token
            # The old token must have been removed on replacement.
            assert old_token not in iface._deferred_messages
            assert new_token in iface._deferred_messages

            # Now the operator presses the OLD (stale) button.
            iface._run_agent_task = fake_run
            from telegram_callbacks import cb_deferred
            update = MagicMock()
            update.callback_query = MagicMock()
            update.callback_query.data = f"deferred_run:{old_token}"
            update.callback_query.answer = AsyncMock()
            update.callback_query.edit_message_text = AsyncMock()
            update.callback_query.from_user = MagicMock()
            update.callback_query.from_user.id = 42
            await cb_deferred(iface, update, ctx)

            return new_token

        new_token = asyncio.run(_run())
        # Nothing ran (stale button expired), and the new entry is untouched.
        assert ran == []
        assert new_token in iface._deferred_messages

    def test_concurrent_same_owner_double_press(self):
        """Pressing Run from two Telegram clients (same user_id) at once runs the task exactly once.

        asyncio is cooperative: the atomic pop before the first await ensures
        only the first callback invocation wins; the second sees None and treats
        it as 'expired'.
        """
        iface = _make_iface()
        token = _make_deferred(iface, user_id=42, text="concurrent task")

        run_count = []

        async def _run():
            async def fake_run(update, ctx, text, images=None):
                run_count.append(text)

            iface._run_agent_task = fake_run

            from telegram_callbacks import cb_deferred

            def _make_cb_update(tok):
                u = MagicMock()
                u.callback_query = MagicMock()
                u.callback_query.data = f"deferred_run:{tok}"
                u.callback_query.answer = AsyncMock()
                u.callback_query.edit_message_text = AsyncMock()
                u.callback_query.from_user = MagicMock()
                u.callback_query.from_user.id = 42
                return u

            ctx = _make_ctx()
            # Schedule both callbacks concurrently; gather lets them interleave
            # at await points, exercising the race window.
            await asyncio.gather(
                cb_deferred(iface, _make_cb_update(token), ctx),
                cb_deferred(iface, _make_cb_update(token), ctx),
            )

        asyncio.run(_run())
        # Exactly one run, not two.
        assert run_count == ["concurrent task"]
        assert token not in iface._deferred_messages


# ---------------------------------------------------------------------------
# Shared session admission across aliases; sender-owned offers (2.1)
# ---------------------------------------------------------------------------


def _two_alias_iface():
    iface = make_real_iface({42, 7})
    iface.agent_handler = MagicMock(return_value="done")
    return iface


def _handler_texts(iface) -> list[str]:
    return [c.args[1] for c in iface.agent_handler.call_args_list]


@pytest.mark.asyncio
@pytest.mark.parametrize("images", [None, ["/tmp/upload.jpg"]], ids=["text", "captioned-media"])
async def test_text_from_another_alias_is_deferred_while_session_busy(images):
    iface = _two_alias_iface()
    task, release = await start_paused_turn(iface, 42, "first")
    other = _make_update(7, "second")
    await iface._run_agent_task(other, _make_ctx(), "second", images=images)
    release.set()
    await asyncio.wait_for(task, BARRIER_TIMEOUT)
    await drain_flush_tasks(iface)
    assert _handler_texts(iface) == ["first"]
    assert [(d.user_id, d.images) for d in iface._deferred_messages.values()] == [
        (7, list(images or [])),
    ]


@pytest.mark.asyncio
async def test_resume_from_another_alias_is_refused_while_session_busy():
    iface = _two_alias_iface()
    iface.agent = MagicMock()
    iface.agent.checkpoint_store.list_eligible.return_value = [{
        "trace_id": "r-aaaa0001", "user_goal": "goal A", "step": 2, "max_steps": 8,
        "error_info": {"type": "timeout", "retryable": True}, "created_at": "x",
    }]
    task, release = await start_paused_turn(iface, 42, "first")
    other = _make_update(7)
    await cmd_resume(iface, other, _make_ctx(["1"]))
    release.set()
    await asyncio.wait_for(task, BARRIER_TIMEOUT)
    await drain_flush_tasks(iface)
    assert [c.args[0] for c in other.effective_message.reply_text.call_args_list] == [RESUME_BUSY]
    assert _handler_texts(iface) == ["first"]
    assert iface._deferred_messages == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("fails", [False, True])
async def test_each_sender_gets_its_own_offer_after_the_turn(fails):
    iface = _two_alias_iface()
    if fails:
        iface.agent_handler.side_effect = RuntimeError("boom")
    task, release = await start_paused_turn(iface, 42, "first")
    from_7 = _make_update(7, "seven")
    from_42 = _make_update(42, "forty-two")
    await iface._run_agent_task(from_7, _make_ctx(), "seven")
    await iface._run_agent_task(from_42, _make_ctx(), "forty-two")
    release.set()
    await asyncio.wait_for(task, BARRIER_TIMEOUT)
    await drain_flush_tasks(iface)

    assert _handler_texts(iface) == ["first"]  # neither deferred prompt ran
    tok7 = iface._current_deferred_token[7]
    tok42 = iface._current_deferred_token[42]
    by_token = iface._deferred_messages
    assert offered_token(by_token[tok7].source_message) == tok7
    assert offered_token(by_token[tok42].source_message) == tok42
    assert by_token[tok7].source_message is from_7.effective_message
    # Owner denial: 7 cannot redeem 42's control; single-use redemption by 42.
    iface._run_agent_task = AsyncMock()
    denied = deferred_callback(tok42, 7)
    await cb_deferred(iface, denied, _make_ctx())
    assert denied.callback_query.answer.call_args.kwargs.get("show_alert") is True
    assert tok42 in iface._deferred_messages
    await cb_deferred(iface, deferred_callback(tok42, 42), _make_ctx())
    again = deferred_callback(tok42, 42)
    await cb_deferred(iface, again, _make_ctx())
    assert iface._run_agent_task.await_count == 1
    assert "expired" in again.callback_query.edit_message_text.call_args.args[0]
    assert iface._current_deferred_token == {7: tok7}


@pytest.mark.asyncio
async def test_deferred_run_while_busy_is_deferred_again_and_consumed():
    iface = _two_alias_iface()
    token = _make_deferred(iface, 7, "later")
    iface._pending_offers.clear()  # already offered
    task, release = await start_paused_turn(iface, 42, "first")
    await cb_deferred(iface, deferred_callback(token, 7), _make_ctx())
    again = deferred_callback(token, 7)
    await cb_deferred(iface, again, _make_ctx())
    release.set()
    await asyncio.wait_for(task, BARRIER_TIMEOUT)
    await drain_flush_tasks(iface)
    assert _handler_texts(iface) == ["first"]
    assert token not in iface._deferred_messages
    new_token = iface._current_deferred_token[7]
    assert iface._deferred_messages[new_token].task_text == "later"
    assert "expired" in again.callback_query.edit_message_text.call_args.args[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("sender", [42, 7])
async def test_in_flight_offer_expires_when_newer_deferral_arrives(sender):
    iface = _two_alias_iface()
    task1, release1 = await start_paused_turn(iface, 42, "turn one")
    old_update = _make_update(sender, "old")
    await iface._run_agent_task(old_update, _make_ctx(), "old")
    old_token = iface._current_deferred_token[sender]
    # Hold the old offer's send in flight.
    sending, finish_send = asyncio.Event(), asyncio.Event()

    async def slow_offer(*_a, **_k):
        sending.set()
        await asyncio.wait_for(finish_send.wait(), BARRIER_TIMEOUT)

    old_update.effective_message.reply_text = AsyncMock(side_effect=slow_offer)
    release1.set()
    await asyncio.wait_for(sending.wait(), BARRIER_TIMEOUT)

    task2, release2 = await start_paused_turn(iface, 42, "turn two")
    new_update = _make_update(sender, "new")
    await iface._run_agent_task(new_update, _make_ctx(), "new")
    new_token = iface._current_deferred_token[sender]
    release2.set()
    await asyncio.wait_for(task2, BARRIER_TIMEOUT)
    finish_send.set()
    await asyncio.wait_for(task1, BARRIER_TIMEOUT)
    await drain_flush_tasks(iface)

    assert offered_token(new_update.effective_message) == new_token
    assert iface._current_deferred_token == {sender: new_token}
    assert old_token not in iface._deferred_messages
    iface._run_agent_task = AsyncMock()
    stale = deferred_callback(old_token, sender)
    await cb_deferred(iface, stale, _make_ctx())
    iface._run_agent_task.assert_not_awaited()
    assert "expired" in stale.callback_query.edit_message_text.call_args.args[0]
    assert new_token in iface._deferred_messages
