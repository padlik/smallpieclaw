"""REQ-03/05/06 runtime fixes (synthetic data, no network, no VM).

REQ-03: a cancelled deferred call's TOOL_END carries ``dur_ms`` and ``exit_code``.
REQ-05: an unexpected ordinary LLM adapter/callback exception closes the LLM
span once, without changing the exception, cancellation semantics (a cancel
is never an LLM_FAILED) or privacy.
REQ-06: startup completes only after the startup notice flush finished, bounded
so a stuck flush cannot block startup indefinitely.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from structlog.testing import capture_logs

import agent_logging as al

SECRET = "synthetic-secret-REQ0506-abcdef"


def _events(logs: Sequence[Mapping[str, Any]], event_type: str) -> list[Mapping[str, Any]]:
    return [r for r in logs if r.get("event_type") == event_type]


# --- REQ-03 -----------------------------------------------------------------

def test_cancelled_deferred_call_end_carries_duration_and_exit_code(
    make_builtin_executor, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import builtin_executor as be

    exc = make_builtin_executor()
    exc._exec_table["file_write"] = lambda args, _ctx: exc._requires_confirmation(
        "file_write", args, "write a file",
    )
    monkeypatch.setattr(be.time, "perf_counter", lambda: 100.0)
    result = exc.execute("file_write", {"path": "x", "content": "y"})
    assert result["requires_confirmation"] is True
    monkeypatch.setattr(be.time, "perf_counter", lambda: 102.5)
    with capture_logs() as logs:
        exc.cancel(result["token"])
    (end,) = _events(logs, "TOOL_END")
    assert end["cancelled"] is True
    assert end["exit_code"] == -1
    assert end["dur_ms"] == 2500


def test_cancel_of_unknown_token_emits_nothing(make_builtin_executor) -> None:
    exc = make_builtin_executor()
    with capture_logs() as logs:
        exc.cancel("unknown-token")
    assert _events(logs, "TOOL_END") == []


# --- REQ-05 -----------------------------------------------------------------

def _client(cancel_requested: bool = False) -> SimpleNamespace:
    from llm_client import LLMClient

    model = SimpleNamespace(upstream_id="m-1", provider_id="p")
    return SimpleNamespace(
        _run_model=SimpleNamespace(model=model),
        _cancel_requested=lambda: cancel_requested,
        _elapsed_ms=LLMClient._elapsed_ms,
    )


def _invoke_raising(exc: BaseException, *, cancel_requested: bool = False) -> tuple[BaseException, list]:
    from llm_client import LLMClient

    def invoke() -> str:
        raise exc

    with capture_logs() as logs, pytest.raises(BaseException) as raised:
        LLMClient._logged_chat_invocation(_client(cancel_requested), "text", invoke)  # type: ignore[arg-type]
    return raised.value, logs


def test_unexpected_adapter_exception_closes_span_once_unchanged() -> None:
    original = RuntimeError(SECRET)
    raised, logs = _invoke_raising(original)
    assert raised is original
    (failed,) = _events(logs, "LLM_FAILED")
    assert failed["error_type"] == "RuntimeError"
    assert failed["err"] == "unexpected_error"
    assert failed["model"] == "m-1" and failed["provider"] == "p" and "dur_ms" in failed
    assert SECRET not in repr(logs)
    assert _events(logs, "LLM_END") == []


def test_callback_type_error_closes_span_once_unchanged() -> None:
    original = TypeError(SECRET)
    raised, logs = _invoke_raising(original)
    assert raised is original
    assert len(_events(logs, "LLM_FAILED")) == 1
    assert SECRET not in repr(logs)


@pytest.mark.parametrize("exc_type", [KeyboardInterrupt, asyncio.CancelledError])
def test_base_exception_interruption_propagates_without_failure_event(exc_type) -> None:
    original = exc_type()
    raised, logs = _invoke_raising(original)
    assert raised is original
    assert _events(logs, "LLM_FAILED") == []


def test_unexpected_exception_racing_cancel_is_unchanged_and_not_a_failure() -> None:
    original = RuntimeError(SECRET)
    raised, logs = _invoke_raising(original, cancel_requested=True)
    assert raised is original
    assert _events(logs, "LLM_FAILED") == []


def test_classified_failure_racing_cancel_stays_an_unlogged_cancellation() -> None:
    from providers._errors import LLMCancelledError

    raised, logs = _invoke_raising(ValueError(SECRET), cancel_requested=True)
    assert isinstance(raised, LLMCancelledError)
    assert _events(logs, "LLM_FAILED") == []
    assert SECRET not in repr(logs)


# --- REQ-06 -----------------------------------------------------------------

def _post_init_iface(flush) -> Any:
    from telegram_interface import TelegramInterface

    iface = TelegramInterface.__new__(TelegramInterface)
    iface.allowed_ids = {7}
    iface._flush_tasks = set()
    iface._flush_scheduled_notices = flush
    return iface


def _app() -> MagicMock:
    app = MagicMock()
    app.bot.set_my_commands = AsyncMock()
    app.bot.send_message = AsyncMock()
    return app


def test_finish_startup_waits_for_startup_notice_flush(monkeypatch: pytest.MonkeyPatch) -> None:
    order: list[str] = []

    async def flush() -> None:
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        order.append("flushed")

    monkeypatch.setattr(al, "finish_startup", lambda: order.append("finish") or None)
    iface = _post_init_iface(flush)
    asyncio.run(iface._post_init(_app()))
    assert order == ["flushed", "finish"]


def test_stuck_notice_flush_does_not_block_startup_or_get_cancelled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import telegram_interface as ti

    monkeypatch.setattr(ti, "_STARTUP_NOTICE_FLUSH_TIMEOUT_S", 0.05)
    order: list[str] = []
    monkeypatch.setattr(al, "finish_startup", lambda: order.append("finish") or None)

    async def run() -> tuple[bool, bool]:
        release = asyncio.Event()

        async def flush() -> None:
            await release.wait()
            order.append("flushed")

        iface = _post_init_iface(flush)
        await iface._post_init(_app())
        (task,) = list(iface._flush_tasks)
        pending_after_startup = not task.done()
        release.set()
        await task
        return pending_after_startup, task.cancelled()

    pending, cancelled = asyncio.run(run())
    assert pending and not cancelled
    assert order == ["finish", "flushed"]


def test_failed_notice_flush_still_finishes_startup(monkeypatch: pytest.MonkeyPatch) -> None:
    order: list[str] = []

    async def flush() -> None:
        raise RuntimeError(SECRET)

    monkeypatch.setattr(al, "finish_startup", lambda: order.append("finish") or None)
    asyncio.run(_post_init_iface(flush)._post_init(_app()))
    assert order == ["finish"]
