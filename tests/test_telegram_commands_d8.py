"""Task 9.8: per-site D8 tests for handled Telegram command failures (synthetic data)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from structlog.testing import capture_logs

import telegram_commands as tc


def _one(logs: list[dict], event: str) -> dict:
    matches = [r for r in logs if r.get("event") == event]
    assert len(matches) == 1, [r.get("event") for r in logs]
    return matches[0]


def test_session_outcome_report_failure() -> None:
    iface = MagicMock()
    iface._safe_edit = AsyncMock(side_effect=RuntimeError("synthetic edit"))

    async def run() -> None:
        work = asyncio.get_running_loop().create_future()
        work.set_result("done")
        await tc._report_worker_outcome(iface, MagicMock(), work, "failed")

    with capture_logs() as logs:
        asyncio.run(run())
    record = _one(logs, "Could not report session command outcome")
    assert (record["error_type"], record["err"]) == ("RuntimeError", "synthetic edit")


def test_live_mode_update_failure() -> None:
    class _Agent:
        @property
        def creativity_mode(self) -> str:
            return "x"

        @creativity_mode.setter
        def creativity_mode(self, _value: str) -> None:
            raise RuntimeError("synthetic mode")

    iface = SimpleNamespace(_config={}, agent=_Agent())
    with capture_logs() as logs:
        tc._apply_mode(iface, "creative")
    assert iface._config["agent"]["mode"] == "creative"
    record = _one(logs, "Live agent mode update failed")
    assert (record["error_type"], record["err"]) == ("RuntimeError", "synthetic mode")


def test_show_context_build_failure() -> None:
    iface = MagicMock()
    iface._is_authorized.return_value = True
    iface.agent.build_system_prompt.side_effect = RuntimeError("synthetic prompt")
    message = MagicMock()
    message.reply_text = AsyncMock()
    update = SimpleNamespace(
        effective_message=message, effective_user=SimpleNamespace(id=1),
        effective_chat=SimpleNamespace(id=1),
    )
    with capture_logs() as logs:
        asyncio.run(tc.cmd_show_ctx(iface, update, MagicMock()))
    record = _one(logs, "System prompt could not be built for /show_ctx")
    assert (record["error_type"], record["err"]) == ("RuntimeError", "synthetic prompt")
    message.reply_text.assert_awaited_once()
