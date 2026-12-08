"""Daemon shutdown wakes admitted root confirmation waits fail-closed.

Only the daemon-shutdown path denies pending operator confirmations and
extension prompts; ordinary turn cancellation is unchanged. Synchronization
uses ``threading.Event`` barriers; no sleeps.
"""

from __future__ import annotations

import threading
from typing import Any
from unittest.mock import MagicMock

from confirmation import ConfirmationManager

_WAIT = 5.0


def _waiting(fn: Any) -> tuple[threading.Thread, dict, threading.Event]:
    """Run *fn(progress_cb)* on a thread; return (thread, box, prompted)."""
    box: dict = {}
    prompted = threading.Event()

    def target() -> None:
        box["result"] = fn(lambda _msg: prompted.set())

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    return thread, box, prompted


class TestShutdownDeniesConfirmations:
    def test_pending_confirmation_is_denied_and_late_approval_ignored(self) -> None:
        mgr = ConfirmationManager()
        thread, box, prompted = _waiting(
            lambda cb: mgr.request_confirmation("tok-1", "shell", "rm", cb),
        )
        assert prompted.wait(_WAIT)
        mgr.deny_pending_for_shutdown()
        mgr.signal_confirmation("tok-1", True)  # a late operator approval
        thread.join(_WAIT)
        assert not thread.is_alive()
        assert box["result"] is False

    def test_confirmation_requested_after_shutdown_is_denied_without_prompt(self) -> None:
        mgr = ConfirmationManager()
        mgr.deny_pending_for_shutdown()
        prompt = MagicMock()
        assert mgr.request_confirmation("tok-2", "shell", "ls", prompt) is False
        prompt.assert_not_called()

    def test_pending_extension_is_answered_no(self) -> None:
        mgr = ConfirmationManager()
        thread, box, prompted = _waiting(lambda cb: mgr.request_extension(10, cb))
        assert prompted.wait(_WAIT)
        mgr.deny_pending_for_shutdown()
        thread.join(_WAIT)
        assert not thread.is_alive()
        assert box["result"] == "no"
        assert mgr.request_extension(10, MagicMock()) == "no"

    def test_ordinary_signal_still_confirms_without_shutdown(self) -> None:
        mgr = ConfirmationManager()
        thread, box, prompted = _waiting(
            lambda cb: mgr.request_confirmation("tok-3", "shell", "ls", cb),
        )
        assert prompted.wait(_WAIT)
        mgr.signal_confirmation("tok-3", True)
        thread.join(_WAIT)
        assert box["result"] is True


class TestControllerAndTelegramWiring:
    def test_controller_delegates_shutdown_denial(self) -> None:
        from agent_controller import AgentController

        controller = AgentController.__new__(AgentController)
        controller._confirmation = MagicMock()
        controller.deny_confirmations_for_shutdown()
        controller._confirmation.deny_pending_for_shutdown.assert_called_once_with()

    def test_telegram_quiesce_denies_root_confirmations(self, monkeypatch: Any) -> None:
        from tests.test_telegram_lifecycle import _World

        world = _World(monkeypatch)
        agent = MagicMock()
        world.iface.agent = agent
        world.stop.request()
        world.run()
        agent.cancel.assert_called_once_with()
        agent.deny_confirmations_for_shutdown.assert_called_once_with()
