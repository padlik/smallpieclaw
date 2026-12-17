"""Task 9.8: per-site D8 tests for handled Telegram interface failures (synthetic data)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from structlog.testing import capture_logs
from telegram import Update

import telegram_interface as ti
from telegram_interface import TelegramInterface, _ProgressPanel


def _err(name: str = "x") -> RuntimeError:
    return RuntimeError(f"synthetic {name}")


def _events(logs: list[dict]) -> dict[str, dict]:
    return {r["event"]: r for r in logs if "error_type" in r}


def _assert(logs: list[dict], *expected: str) -> dict[str, dict]:
    found = _events(logs)
    for event in expected:
        assert event in found, (event, sorted(found))
        assert found[event]["error_type"] == "RuntimeError", found[event]
    return found


def _capture(coro) -> list[dict]:
    with capture_logs() as logs:
        asyncio.run(coro)
    return logs


def _iface() -> TelegramInterface:
    return TelegramInterface.__new__(TelegramInterface)


def _failing_message() -> MagicMock:
    message = MagicMock()
    for name in ("edit_text", "reply_text", "reply_photo", "reply_document"):
        setattr(message, name, AsyncMock(side_effect=_err(name)))
    return message


def test_safe_edit_fallback_and_final_failures() -> None:
    _assert(_capture(_iface()._safe_edit(_failing_message(), "t")),
            "Message edit failed; retrying as plain text", "Message edit failed")


def test_safe_edit_html_fallback_and_final_failures() -> None:
    _assert(_capture(_iface()._safe_edit_html(_failing_message(), "<b>t</b>")),
            "HTML message edit failed; retrying as plain text", "HTML message edit failed")


def test_send_safe_fallback_and_final_failures() -> None:
    _assert(_capture(TelegramInterface._send_safe(_failing_message(), "t")),
            "Message reply failed; retrying as plain text", "Message reply failed")


def test_safe_reply_fallback_and_final_failures() -> None:
    _assert(_capture(_iface()._safe_reply(_failing_message(), "t")),
            "Safe reply failed; retrying truncated", "Safe reply failed")


def test_verbose_event_fallback_and_final_failures() -> None:
    bot = MagicMock()
    bot.send_message = AsyncMock(side_effect=_err("send"))
    _assert(_capture(_iface()._send_verbose_event(bot, 1, "t")),
            "Verbose progress HTML send failed; retrying as plain text",
            "Verbose progress message send failed")


def test_send_file_failure(tmp_path) -> None:
    path = tmp_path / "a.txt"
    path.write_text("x")
    message = _failing_message()
    message.reply_text = AsyncMock()  # the user-visible error notice is delivered
    found = _assert(_capture(_iface()._send_file_to_chat(message, str(path), "c")),
                    "Failed to send file")
    assert found["Failed to send file"]["path"] == str(path)


def test_error_handler_failures() -> None:
    update = MagicMock(spec=Update)
    update.effective_message = _failing_message()
    ctx = SimpleNamespace(error=_err("handler"))
    found = _assert(_capture(_iface()._error_handler(update, ctx)),
                    "Unhandled exception in update handler", "Error notice to user failed")
    assert found["Unhandled exception in update handler"]["log_level"] == "error"


def test_polling_task_failure() -> None:
    async def run() -> None:
        async def boom() -> None:
            raise _err("poll")

        task = asyncio.get_running_loop().create_task(boom())
        await asyncio.gather(task, return_exceptions=True)
        TelegramInterface._polling_ended(task, None)

    found = _assert(_capture(run()), "Telegram polling task failed")
    assert found["Telegram polling task failed"]["log_level"] == "error"


def test_shutdown_step_failure() -> None:
    async def step() -> None:
        raise _err("step")

    found = _assert(_capture(TelegramInterface._quiesce_step("updater stop", step())),
                    "Telegram shutdown step failed")
    assert found["Telegram shutdown step failed"]["step"] == "updater stop"


def test_deferred_prompt_failure() -> None:
    iface = _iface()
    deferred = SimpleNamespace(
        user_id=7, token="t", task_text="synthetic", images=None,
        source_message=_failing_message(),
    )
    found = _assert(_capture(iface._send_deferred_prompt(deferred)), "Could not send deferred prompt")
    assert found["Could not send deferred prompt"]["user_id"] == 7


def test_resume_announcement_failure() -> None:
    update = SimpleNamespace(effective_message=_failing_message())
    with capture_logs() as logs:
        ok = asyncio.run(_iface()._announce(update, "a", 7))
    assert ok is False
    assert _assert(logs, "Resume announcement failed; not dispatching")[
        "Resume announcement failed; not dispatching"]["user_id"] == 7


def _panel() -> _ProgressPanel:
    panel = _ProgressPanel.__new__(_ProgressPanel)
    panel._chat_id = 1
    panel._ctx = SimpleNamespace(bot=MagicMock())
    return panel


def test_typing_indicator_failure(monkeypatch) -> None:
    panel = _panel()
    panel._ctx.bot.send_chat_action = AsyncMock(side_effect=_err("typing"))

    async def stop(_seconds: float) -> None:
        raise asyncio.CancelledError

    monkeypatch.setattr(ti.asyncio, "sleep", stop)
    with capture_logs() as logs, pytest.raises(asyncio.CancelledError):
        asyncio.run(panel.typing_loop())
    assert _assert(logs, "Typing indicator send failed")["Typing indicator send failed"]["log_level"] == "debug"


def test_file_progress_decode_failure() -> None:
    panel = _panel()
    panel._interface = MagicMock()
    with capture_logs() as logs:
        panel._handle_file_progress("__FILE__:YQ:YQ")  # bad padding: binascii.Error
    found = _events(logs)
    assert found["File progress signal could not be decoded"]["error_type"] == "Error"
    panel._interface._submit_send.assert_not_called()


def test_milestone_send_and_submit_failures() -> None:
    async def run() -> list[dict]:
        panel = _panel()
        panel._loop = asyncio.get_running_loop()
        panel._ctx.bot.send_message = AsyncMock(side_effect=_err("milestone"))
        captured: list = []
        panel._interface = MagicMock()
        panel._interface._submit_send.side_effect = captured.append
        with capture_logs() as logs:
            panel.milestone_notify(3)
            await captured[0]

            def refuse(coro) -> None:
                coro.close()
                raise _err("submit")

            panel._interface._submit_send.side_effect = refuse
            panel.milestone_notify(4)
        return logs

    _assert(asyncio.run(run()), "Step milestone message send failed", "Step milestone submission failed")


def test_error_handler_network_timeout() -> None:
    import httpx

    update = MagicMock(spec=Update)
    update.effective_message = _failing_message()
    ctx = SimpleNamespace(error=httpx.ConnectTimeout("synthetic timeout"))
    found = _events(_capture(_iface()._error_handler(update, ctx)))
    record = found["Network timeout in update handler (transient)"]
    assert (record["error_type"], record["log_level"]) == ("ConnectTimeout", "warning")


def _broadcast_iface() -> tuple[TelegramInterface, list]:
    iface = _iface()
    iface._app = MagicMock()
    iface._app.bot.send_message = AsyncMock(side_effect=_err("send"))
    iface.allowed_ids = {7}
    captured: list = []
    iface._submit_send = lambda coro: captured.append(coro) or MagicMock()
    return iface, captured


@pytest.mark.parametrize(("send", "event"), [
    (lambda i: i.send_message_to_users("t"), "Could not send message"),
    (lambda i: i.send_html_to_users("<b>t</b>"), "Could not send HTML message"),
    (lambda i: i.send_subagent_confirmation_prompt("tok", "write_file", "d"),
     "Could not send sub-agent confirm prompt"),
])
def test_broadcast_send_failure(send, event) -> None:
    iface, captured = _broadcast_iface()
    send(iface)
    found = _assert(_capture(captured[0]), event)
    assert found[event]["user_id"] == 7


def test_scheduled_notice_send_failure() -> None:
    from telegram_formatter import ResultNotice

    iface, _ = _broadcast_iface()
    notice = ResultNotice(text="t", details_run_id=None)
    found = _assert(_capture(iface._send_scheduled_notice(notice)), "Could not send scheduled notice")
    assert found["Could not send scheduled notice"]["user_id"] == 7


def test_register_bot_commands_failure() -> None:
    iface = _iface()
    app = MagicMock()
    app.bot.set_my_commands = AsyncMock(side_effect=_err("commands"))
    iface._flush_scheduled_notices = AsyncMock()
    iface._flush_tasks = set()
    _assert(_capture(iface._post_init(app)), "Could not register bot commands")


def _turn_update() -> SimpleNamespace:
    return SimpleNamespace(effective_user=SimpleNamespace(id=7), effective_message=_failing_message())


def test_busy_resume_reply_failure(monkeypatch) -> None:
    iface = _iface()
    monkeypatch.setattr(ti, "_stop_requested", lambda _i: False)
    iface._session_busy = lambda: True
    found = _assert(_capture(iface._run_agent_task(_turn_update(), MagicMock(), "t", resume_from="r-1")),
                    "Could not send busy /resume reply")
    assert found["Could not send busy /resume reply"]["user_id"] == 7


def test_busy_session_reply_failure(monkeypatch) -> None:
    iface = _iface()
    monkeypatch.setattr(ti, "_stop_requested", lambda _i: False)
    iface._session_busy = lambda: True
    iface._current_deferred_token, iface._deferred_messages, iface._pending_offers = {}, {}, []
    _assert(_capture(iface._run_agent_task(_turn_update(), MagicMock(), "t")), "Busy-session reply failed")
    assert len(iface._deferred_messages) == 1


def test_processing_reply_failure() -> None:
    iface = _iface()
    iface._complete_turn = AsyncMock()
    _assert(_capture(iface._dispatch_admitted_turn(_turn_update(), MagicMock(), "t", None, 7)),
            "Processing reply failed; turn not dispatched")
    iface._complete_turn.assert_not_called()


def test_turn_cleanup_failure_while_cancelling() -> None:
    from tests.telegram_runner_helpers import BARRIER_TIMEOUT, make_ctx, make_real_iface, make_update, pause_replies

    async def run() -> None:
        iface = make_real_iface({42})
        iface._end_turn = AsyncMock(side_effect=_err("cleanup"))
        owner = make_update(42, "first")
        reached, _release = pause_replies(owner, "🔄 Processing")
        turn = asyncio.create_task(iface._run_agent_task(owner, make_ctx(), "first"))
        await asyncio.wait_for(reached.wait(), BARRIER_TIMEOUT)
        turn.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(turn, BARRIER_TIMEOUT)

    found = _assert(_capture(run()), "Turn cleanup failed while cancelling")
    assert (found["Turn cleanup failed while cancelling"]["user_id"],
            found["Turn cleanup failed while cancelling"]["log_level"]) == (42, "error")


def test_agent_error_failure() -> None:
    from tests.telegram_runner_helpers import make_ctx, make_real_iface, make_update

    iface = make_real_iface({42})
    iface.agent_handler = MagicMock(side_effect=_err("agent"))
    found = _assert(_capture(iface._run_agent_task(make_update(42, "t"), make_ctx(), "t")), "Agent error")
    assert (found["Agent error"]["user_id"], found["Agent error"]["log_level"]) == (42, "error")


def test_file_download_failure() -> None:
    from tests.test_telegram_file_upload import _make_document_update
    from tests.telegram_runner_helpers import make_ctx, make_real_iface

    iface = make_real_iface({42})
    update = _make_document_update(user_id=42)
    ctx = make_ctx()
    ctx.bot.get_file = AsyncMock(side_effect=_err("download"))
    found = _assert(_capture(iface._on_file(update, ctx)), "File download failed")
    assert found["File download failed"]["user_id"] == 42


def test_owner_drain_early_start_failure() -> None:
    iface = _iface()
    iface.agent = None
    iface._update_tasks, iface._flush_tasks = set(), set()
    iface._close_transport = MagicMock()
    iface._await_accepted_sends = AsyncMock()
    drain = MagicMock()
    drain.begin_cancellation.return_value = False

    async def run() -> None:
        loop = asyncio.get_running_loop()
        real = loop.run_in_executor
        calls = iter([_err("executor")])

        def first_fails(executor, fn, *args):
            failure = next(calls, None)
            if failure is not None:
                raise failure
            return real(executor, fn, *args)

        loop.run_in_executor = first_fails
        await iface._quiesce(MagicMock(), set(), drain)

    _assert(_capture(run()), "Could not start the owner drain early; retrying after ingress stops")
    assert drain.wait_drained.call_count == 1
