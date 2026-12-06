"""Tests for the /resume Telegram command edge cases.

These tests exercise checkpoint listing, selection, refusal, and the
routing of a resumed run through ``_run_agent_task`` so it shares the same
progress-panel / result-display path as a normal message.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from telegram_commands import cmd_resume
from tests.telegram_runner_helpers import (
    BARRIER_TIMEOUT,
    RESUME_BUSY,
    drain_flush_tasks,
    make_ctx as _make_ctx,
    make_deferred as _make_deferred,
    make_real_iface,
    make_update as _make_real_update,
    pause_replies,
    start_paused_turn,
)


def _make_iface(checkpoints=None, lock_locked=False):
    """Build a mock TelegramInterface for /resume tests."""
    iface = MagicMock()
    iface._is_authorized.return_value = True

    iface._session_busy.return_value = lock_locked

    checkpoint_store = MagicMock()
    checkpoint_store.list_eligible.return_value = checkpoints or []

    agent = MagicMock()
    agent.checkpoint_store = checkpoint_store
    iface.agent = agent
    return iface


def _make_update(args=None):
    """Build a mock Update + Context for /resume tests."""
    user = MagicMock()
    user.id = 12345

    msg = MagicMock()
    msg.reply_text = AsyncMock()

    update = MagicMock()
    update.effective_user = user
    update.effective_message = msg

    ctx = MagicMock()
    ctx.args = args or []
    return update, ctx


@pytest.mark.asyncio
async def test_resume_busy_agent_rejected():
    """A running agent causes /resume to be rejected immediately."""
    iface = _make_iface(lock_locked=True)
    update, ctx = _make_update()
    await cmd_resume(iface, update, ctx)
    call_args = update.effective_message.reply_text.call_args
    assert call_args[0][0] == RESUME_BUSY
    iface._run_agent_task.assert_not_called()


@pytest.mark.asyncio
async def test_resume_no_checkpoint_store():
    """If the agent has no checkpoint_store, /resume reports nothing available."""
    iface = _make_iface()
    iface.agent.checkpoint_store = None
    update, ctx = _make_update()
    await cmd_resume(iface, update, ctx)
    call_args = update.effective_message.reply_text.call_args
    assert "No unfinished runs" in call_args[0][0]


@pytest.mark.asyncio
async def test_resume_no_checkpoints():
    """An empty checkpoint list reports nothing to resume."""
    iface = _make_iface(checkpoints=[])
    update, ctx = _make_update()
    await cmd_resume(iface, update, ctx)
    call_args = update.effective_message.reply_text.call_args
    assert "No unfinished runs" in call_args[0][0]


@pytest.mark.asyncio
async def test_resume_non_retryable_is_not_offered(tmp_path):
    """A non-retryable checkpoint is excluded from /resume and stays on disk."""
    from checkpoint_store import CheckpointStore

    checkpoint = {
        "trace_id": "r-test123",
        "user_goal": "test goal",
        "step": 3,
        "max_steps": 8,
        "error_info": {
            "type": "context",
            "retryable": False,
            "message": "Context too long",
            "detail": "...",
        },
        "created_at": "2026-08-21T14:30:00Z",
    }
    store = CheckpointStore(str(tmp_path))
    assert store.save("r-test123", checkpoint)
    iface = _make_iface()
    iface.agent.checkpoint_store = store
    update, ctx = _make_update()
    await cmd_resume(iface, update, ctx)
    call_args = update.effective_message.reply_text.call_args
    assert call_args[0][0] == "No unfinished runs to resume."
    iface._run_agent_task.assert_not_called()
    assert store.load("r-test123") == checkpoint


@pytest.mark.asyncio
async def test_resume_n_selects_specific():
    """/resume N selects the Nth checkpoint (1-indexed)."""
    cp1 = {
        "trace_id": "r-aaa",
        "user_goal": "goal 1",
        "step": 1,
        "max_steps": 8,
        "error_info": {"type": "timeout", "retryable": True, "message": "timed out", "detail": "..."},
        "created_at": "2026-08-21T10:00:00Z",
    }
    cp2 = {
        "trace_id": "r-bbb",
        "user_goal": "goal 2",
        "step": 2,
        "max_steps": 8,
        "error_info": {"type": "connection", "retryable": True, "message": "conn failed", "detail": "..."},
        "created_at": "2026-08-21T14:00:00Z",
    }
    iface = _make_iface(checkpoints=[cp2, cp1])  # sorted desc by created_at
    update, ctx = _make_update(args=["2"])
    iface._run_agent_task = AsyncMock()
    await cmd_resume(iface, update, ctx)
    iface._run_agent_task.assert_awaited_once()
    call = iface._run_agent_task.call_args
    assert call.args[2] == "goal 1"
    assert call.kwargs["resume_from"] == "r-aaa"
    assert call.kwargs["announcement"] == "💾 Resuming: goal 1 (step 1/8)"


@pytest.mark.asyncio
async def test_resume_multiple_lists():
    """With multiple checkpoints and no arg, /resume lists them."""
    cp1 = {
        "trace_id": "r-aaa",
        "user_goal": "goal 1",
        "step": 1,
        "max_steps": 8,
        "error_info": {"type": "timeout", "retryable": True, "message": "timed out", "detail": "..."},
        "created_at": "2026-08-21T10:00:00Z",
    }
    cp2 = {
        "trace_id": "r-bbb",
        "user_goal": "goal 2",
        "step": 2,
        "max_steps": 8,
        "error_info": {"type": "connection", "retryable": True, "message": "conn failed", "detail": "..."},
        "created_at": "2026-08-21T14:00:00Z",
    }
    iface = _make_iface(checkpoints=[cp2, cp1])
    update, ctx = _make_update()
    await cmd_resume(iface, update, ctx)
    call_args = update.effective_message.reply_text.call_args
    text = call_args[0][0]
    assert "1." in text and "2." in text
    assert "/resume N" in text
    iface._run_agent_task.assert_not_called()


@pytest.mark.asyncio
async def test_resume_invalid_number():
    """An out-of-range checkpoint number is rejected."""
    cp = {
        "trace_id": "r-aaa",
        "user_goal": "goal 1",
        "step": 1,
        "max_steps": 8,
        "error_info": {"type": "timeout", "retryable": True, "message": "timed out", "detail": "..."},
        "created_at": "2026-08-21T10:00:00Z",
    }
    iface = _make_iface(checkpoints=[cp])
    update, ctx = _make_update(args=["5"])
    await cmd_resume(iface, update, ctx)
    call_args = update.effective_message.reply_text.call_args
    assert "Invalid checkpoint number" in call_args[0][0]
    iface._run_agent_task.assert_not_called()


# ---------------------------------------------------------------------------
# Resume intent bound to the admitted request (fix-resume-admission 1.1)
#
# These drive the real ``TelegramInterface._run_agent_task`` with a recording
# agent handler; only the Telegram network objects are mocked.  Every barrier
# wait is bounded so a regression fails instead of hanging.
# ---------------------------------------------------------------------------

_CP_A = {
    "trace_id": "r-aaaa0001",
    "user_goal": "goal A",
    "step": 2,
    "max_steps": 8,
    "error_info": {"type": "timeout", "retryable": True},
    "created_at": "2026-08-03T00:00:00Z",
}


def _real_iface(checkpoints: list[dict]):
    """Return a real interface whose agent exposes ``checkpoints``."""
    iface = make_real_iface()
    iface.agent = MagicMock()
    iface.agent.checkpoint_store.list_eligible.return_value = checkpoints
    return iface


def _texts_of(update) -> list[str]:
    return [c.args[0] for c in update.effective_message.reply_text.call_args_list]


async def _start_paused_resume(iface, update, args=None):
    reached, release = pause_replies(update, "💾 Resuming")
    ctx = _make_ctx(args)
    task = asyncio.create_task(cmd_resume(iface, update, ctx))
    await asyncio.wait_for(reached.wait(), BARRIER_TIMEOUT)
    return task, release


@pytest.mark.asyncio
async def test_overlapping_same_account_resume_n_is_rejected_during_setup():
    iface = _real_iface([_CP_A])
    first = _make_real_update()
    task, release = await _start_paused_resume(iface, first)

    second = _make_real_update()
    await cmd_resume(iface, second, _make_ctx(["1"]))
    release.set()
    await asyncio.wait_for(task, BARRIER_TIMEOUT)
    await drain_flush_tasks(iface)

    assert _texts_of(second) == [RESUME_BUSY]
    assert iface._deferred_messages == {}
    assert iface.agent_handler.call_count == 1
    assert iface.agent_handler.call_args.kwargs["resume_from"] == "r-aaaa0001"


@pytest.mark.asyncio
async def test_ordinary_message_during_resume_setup_is_deferred():
    iface = _real_iface([_CP_A])
    first = _make_real_update()
    task, release = await _start_paused_resume(iface, first)

    await iface._run_agent_task(_make_real_update(text="other"), _make_ctx(), "other")
    release.set()
    await asyncio.wait_for(task, BARRIER_TIMEOUT)
    await drain_flush_tasks(iface)

    assert [d.task_text for d in iface._deferred_messages.values()] == ["other"]
    assert [c.args[1] for c in iface.agent_handler.call_args_list] == ["goal A"]


@pytest.mark.asyncio
async def test_busy_resume_never_defers_and_keeps_existing_deferred_item():
    iface = _real_iface([_CP_A])
    token = _make_deferred(iface, text="earlier")
    before = dict(iface._deferred_messages)
    update = _make_real_update()
    async with iface._session_gate:
        await iface._run_agent_task(
            update, _make_ctx(), "goal A",
            resume_from="r-aaaa0001", announcement="💾 Resuming: goal A (step 2/8)",
        )
    assert _texts_of(update) == [RESUME_BUSY]
    assert iface._deferred_messages == before
    assert iface._current_deferred_token == {42: token}
    iface.agent_handler.assert_not_called()


@pytest.mark.asyncio
async def test_selected_trace_reaches_handler_once_and_registry_uses_new_trace():
    iface = _real_iface([_CP_A])
    iface._prompt_registry = MagicMock()
    update = _make_real_update()
    await cmd_resume(iface, update, _make_ctx())

    assert _texts_of(update)[:2] == ["💾 Resuming: goal A (step 2/8)", "🔄 Processing…"]
    iface.agent_handler.assert_called_once()
    kwargs = iface.agent_handler.call_args.kwargs
    assert kwargs["resume_from"] == "r-aaaa0001"
    assert kwargs["trace_id"] != "r-aaaa0001"
    registry_trace = iface._prompt_registry.start.call_args.args[0]
    assert registry_trace == kwargs["trace_id"]
    # A later ordinary run carries no resume reference.
    await iface._run_agent_task(_make_real_update(), _make_ctx(), "next")
    await drain_flush_tasks(iface)
    assert iface.agent_handler.call_args.kwargs["resume_from"] is None


@pytest.mark.asyncio
async def test_resume_refused_when_another_alias_takes_the_gate_after_early_check():
    """The early busy check passes; final admission finds the shared gate held."""
    iface = _real_iface([_CP_A])
    iface.allowed_ids = {42, 7}
    token = _make_deferred(iface, 42, "earlier")
    real_runner = iface._run_agent_task
    holder: dict = {}

    async def other_alias_wins_then_admit(*args, **kwargs):
        if "resume_from" in kwargs and "task" not in holder:
            holder["task"], holder["release"] = await start_paused_turn(iface, 7, "other")
        return await real_runner(*args, **kwargs)

    iface._run_agent_task = other_alias_wins_then_admit
    update = _make_real_update(42)
    await cmd_resume(iface, update, _make_ctx())
    holder["release"].set()
    await asyncio.wait_for(holder["task"], BARRIER_TIMEOUT)
    await drain_flush_tasks(iface)

    assert _texts_of(update) == [RESUME_BUSY]
    assert [c.args[1] for c in iface.agent_handler.call_args_list] == ["other"]
    assert iface._current_deferred_token == {42: token}
    assert set(iface._deferred_messages) == {token}
