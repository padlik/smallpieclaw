"""Daemon stop request, owner drain and overdue observation (drain-workers-before-teardown 2.x)."""

from __future__ import annotations

import logging
import signal
import threading
from types import SimpleNamespace

import pytest

import daemon_shutdown
from daemon_shutdown import (
    OVERDUE_WARNING,
    UNCONFIRMED_ERROR,
    DrainUnconfirmedError,
    OwnerDrain,
    ShutdownRequest,
)


class _Clock:
    """Controllable monotonic clock."""

    def __init__(self, now: float = 100.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


class TestShutdownRequest:
    def test_new_request_is_not_requested(self) -> None:
        assert ShutdownRequest().requested is False

    def test_repeated_requests_keep_the_first_request_time(self) -> None:
        clock = _Clock()
        stop = ShutdownRequest(clock=clock)
        stop.request()
        clock.now = 500.0
        stop.request()
        assert stop.requested_at == 100.0

    def test_request_wakes_each_waker_once(self) -> None:
        stop = ShutdownRequest()
        woken: list[str] = []
        stop.add_waker(lambda: woken.append("a"))
        stop.request()
        stop.request()
        assert woken == ["a"]

    def test_waker_added_after_request_is_woken_immediately(self) -> None:
        stop = ShutdownRequest()
        stop.request()
        woken: list[str] = []
        stop.add_waker(lambda: woken.append("late"))
        assert woken == ["late"]

    def test_failing_waker_does_not_lose_the_request(self) -> None:
        stop = ShutdownRequest()

        def broken() -> None:
            raise RuntimeError("loop closed")

        stop.add_waker(broken)
        stop.request()
        assert stop.requested is True

    def test_signal_handler_only_records_the_request(self) -> None:
        stop = ShutdownRequest()
        stop.on_signal(signal.SIGTERM, None)
        assert stop.requested is True

    def test_install_replaces_sigterm_and_sigint_handlers(self) -> None:
        saved = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGINT)}
        stop = ShutdownRequest()
        try:
            stop.install_signal_handlers()
            assert signal.getsignal(signal.SIGTERM) == stop.on_signal
            assert signal.getsignal(signal.SIGINT) == stop.on_signal
        finally:
            for sig, handler in saved.items():
                signal.signal(sig, handler)

    def test_repeated_signal_does_not_raise(self) -> None:
        stop = ShutdownRequest()
        stop.on_signal(signal.SIGINT, None)
        stop.on_signal(signal.SIGINT, None)  # second Ctrl-C does not escalate
        assert stop.requested is True


class TestOwnerDrain:
    def test_drain_runs_close_then_cancel_then_best_effort_then_required_waits(self) -> None:
        log: list[str] = []
        drain = OwnerDrain(
            close=[lambda: log.append("close:a"), lambda: log.append("close:b")],
            cancel=[lambda: log.append("cancel")],
            best_effort=[lambda: log.append("join")],
            wait=[lambda: log.append("wait:a") or True, lambda: log.append("wait:b") or True],
        )
        drain.wait_drained()
        assert log == ["close:a", "close:b", "cancel", "join", "wait:a", "wait:b"]
        assert drain.drained is True

    def test_repeated_calls_run_each_step_once(self) -> None:
        log: list[str] = []
        drain = OwnerDrain(
            close=[lambda: log.append("close")], cancel=[lambda: log.append("cancel")],
            wait=[lambda: log.append("wait") or True],
        )
        drain.close_admission()
        drain.begin_cancellation()
        drain.wait_drained()
        drain.begin_cancellation()
        drain.wait_drained()
        assert log == ["close", "cancel", "wait"]

    def test_cancellation_runs_off_the_calling_thread_without_blocking_it(self) -> None:
        entered, release = threading.Event(), threading.Event()
        threads: list[threading.Thread] = []

        def cancel() -> None:
            threads.append(threading.current_thread())
            entered.set()
            assert release.wait(10)

        drain = OwnerDrain(close=[], cancel=[cancel], wait=[])
        drain.begin_cancellation()  # returns while cancellation is still blocked
        assert entered.wait(10)
        assert threads[0] is not threading.current_thread()
        release.set()
        drain.wait_drained()
        assert drain.drained is True

    def test_required_waits_start_only_after_cancellation_finishes(self) -> None:
        log: list[str] = []
        drain = OwnerDrain(
            close=[], cancel=[lambda: log.append("cancel")], wait=[lambda: log.append("wait") or True],
        )
        drain.begin_cancellation()
        drain.wait_drained()
        assert log == ["cancel", "wait"]

    def test_second_waiter_blocks_until_the_first_drain_completes(self) -> None:
        entered, release = threading.Event(), threading.Event()
        drain = OwnerDrain(close=[], wait=[lambda: (entered.set(), release.wait(10))[1]])
        first = threading.Thread(target=drain.wait_drained)
        first.start()
        assert entered.wait(10)
        second_done = threading.Event()
        second = threading.Thread(target=lambda: (drain.wait_drained(), second_done.set()))
        second.start()
        assert drain.drained is False and not second_done.is_set()
        release.set()
        first.join(10)
        second.join(10)
        assert second_done.is_set() and drain.drained is True

    def test_failing_best_effort_step_is_logged_and_the_drain_still_succeeds(
        self, caplog: pytest.LogCaptureFixture,
    ) -> None:
        def broken() -> None:
            raise RuntimeError("join fault")

        drain = OwnerDrain(close=[], best_effort=[broken], wait=[lambda: True])
        with caplog.at_level(logging.WARNING, logger="daemon_shutdown"):
            drain.wait_drained()
        assert drain.drained is True
        assert caplog.records

    @pytest.mark.parametrize("phase", ["close", "wait"])
    def test_failing_required_step_leaves_the_drain_unconfirmed(self, phase: str) -> None:
        def broken() -> bool:
            raise RuntimeError("barrier fault")

        steps = {"close": [], "wait": [lambda: True]}
        steps[phase] = [broken, *steps[phase]]
        drain = OwnerDrain(close=steps["close"], wait=steps["wait"])
        with pytest.raises(DrainUnconfirmedError):
            drain.wait_drained()
        assert drain.drained is False

    def test_required_wait_reporting_not_drained_leaves_the_drain_unconfirmed(self) -> None:
        drain = OwnerDrain(close=[], wait=[lambda: False])
        with pytest.raises(DrainUnconfirmedError):
            drain.wait_drained()
        assert drain.drained is False

    def test_later_caller_after_failure_is_refused_without_blocking(self) -> None:
        drain = OwnerDrain(close=[], wait=[lambda: False])
        with pytest.raises(DrainUnconfirmedError):
            drain.wait_drained()
        with pytest.raises(DrainUnconfirmedError):
            drain.wait_drained()


class TestUnconfirmedHold:
    def test_hold_reports_once_and_blocks_until_released(
        self, caplog: pytest.LogCaptureFixture,
    ) -> None:
        stop = ShutdownRequest()
        done = threading.Event()
        with caplog.at_level(logging.ERROR, logger="daemon_shutdown"):
            first = threading.Thread(target=lambda: (stop.hold_unconfirmed(), done.set()))
            first.start()
            assert stop._unconfirmed_reported.wait(10)
            second = threading.Thread(target=stop.hold_unconfirmed)
            second.start()
            assert not done.is_set() and first.is_alive()
            stop._unconfirmed_release.set()  # test seam: production never releases
            first.join(10)
            second.join(10)
        assert done.is_set()
        assert [r.getMessage() for r in caplog.records] == [UNCONFIRMED_ERROR]

    def test_unconfirmed_error_is_fixed_text(self) -> None:
        assert UNCONFIRMED_ERROR == (
            "Shutdown cannot confirm that admitted work has finished; the daemon keeps "
            "its lock and resources and is not stopping. End it through the service manager."
        )


class TestOverdueObservation:
    def _watch(self, stop: ShutdownRequest) -> threading.Thread:
        stop.start_overdue_watch()
        thread = stop._overdue_watch
        assert thread is not None
        return thread

    def test_deadline_is_measured_from_the_stop_request(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
    ) -> None:
        monkeypatch.setattr(daemon_shutdown, "_DRAIN_OVERDUE_SECONDS", 50.0)
        clock = _Clock(100.0)
        stop = ShutdownRequest(clock=clock)
        stop.request()
        clock.now = 150.0  # the deadline passed before anyone started watching
        with caplog.at_level(logging.WARNING, logger="daemon_shutdown"):
            thread = self._watch(stop)
            assert stop.wait_overdue(10) is True
            thread.join(10)
        assert [r.getMessage() for r in caplog.records] == [OVERDUE_WARNING]

    def test_drain_before_the_deadline_reports_nothing(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
    ) -> None:
        monkeypatch.setattr(daemon_shutdown, "_DRAIN_OVERDUE_SECONDS", 3600.0)
        stop = ShutdownRequest()
        with caplog.at_level(logging.WARNING, logger="daemon_shutdown"):
            thread = self._watch(stop)
            stop.request()
            stop.mark_drained()
            thread.join(10)
        assert not thread.is_alive()
        assert stop.overdue is False
        assert caplog.records == []

    def test_repeated_requests_after_overdue_warn_once(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
    ) -> None:
        monkeypatch.setattr(daemon_shutdown, "_DRAIN_OVERDUE_SECONDS", 0.0)
        stop = ShutdownRequest()
        with caplog.at_level(logging.WARNING, logger="daemon_shutdown"):
            thread = self._watch(stop)
            stop.request()
            assert stop.wait_overdue(10) is True
            stop.request()
            stop.on_signal(signal.SIGTERM, None)
            stop.start_overdue_watch()  # idempotent: no second watcher
            stop.mark_drained()
            thread.join(10)
        assert [r.getMessage() for r in caplog.records] == [OVERDUE_WARNING]

    def test_overdue_warning_is_fixed_text(self) -> None:
        assert OVERDUE_WARNING == (
            "Shutdown is overdue: admitted work is still running. New work stays "
            "refused and the daemon keeps waiting for it to finish; it has not stopped."
        )


class TestCancellationLaunchFailure:
    def _refuse_thread_start(self, monkeypatch: pytest.MonkeyPatch) -> list[str]:
        refused: list[str] = []

        def refuse(thread: threading.Thread) -> None:
            refused.append(thread.name)
            raise RuntimeError("can't start new thread")

        monkeypatch.setattr(daemon_shutdown, "_start_thread", refuse)
        return refused

    def test_launch_failure_does_not_escape_the_caller(self, monkeypatch: pytest.MonkeyPatch) -> None:
        refused = self._refuse_thread_start(monkeypatch)
        drain = OwnerDrain(close=[], cancel=[lambda: None], wait=[lambda: True])
        drain.begin_cancellation()  # e.g. on the Telegram loop: must not raise
        assert refused == ["shutdown-cancellation"]

    def test_unstarted_thread_is_never_joined_and_cancellation_runs_in_the_drain(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        self._refuse_thread_start(monkeypatch)
        log: list[str] = []
        drain = OwnerDrain(
            close=[], cancel=[lambda: log.append("cancel")], wait=[lambda: log.append("wait") or True],
        )
        drain.begin_cancellation()
        drain.wait_drained()
        assert log == ["cancel", "wait"]
        assert drain.drained is True

    def test_fallback_cancellation_runs_on_the_draining_thread(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self._refuse_thread_start(monkeypatch)
        threads: list[threading.Thread] = []
        drain = OwnerDrain(close=[], cancel=[lambda: threads.append(threading.current_thread())], wait=[])
        drain.begin_cancellation()
        worker = threading.Thread(target=drain.wait_drained)
        worker.start()
        worker.join(10)
        assert threads == [worker]


def test_begin_cancellation_reports_whether_its_thread_started(monkeypatch: pytest.MonkeyPatch) -> None:
    assert OwnerDrain(close=[], cancel=[lambda: None], wait=[]).begin_cancellation() is True

    def refuse(thread: threading.Thread) -> None:
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(daemon_shutdown, "_start_thread", refuse)
    drain = OwnerDrain(close=[], cancel=[lambda: None], wait=[])
    assert drain.begin_cancellation() is False
    assert drain.begin_cancellation() is False  # repeated calls keep reporting it


class TestConcurrentCancellationLaunch:
    """A second caller must see the first caller's actual launch outcome."""

    def _blocked_launch(
        self, monkeypatch: pytest.MonkeyPatch, *, succeed: bool,
    ) -> SimpleNamespace:
        state = SimpleNamespace(entered=threading.Event(), release=threading.Event(), waiting=threading.Event())

        def start(thread: threading.Thread) -> None:
            state.entered.set()
            assert state.release.wait(10)
            if not succeed:
                raise RuntimeError("can't start new thread")
            thread.start()

        monkeypatch.setattr(daemon_shutdown, "_start_thread", start)
        original = OwnerDrain._await_launch_outcome

        def spy(drain: OwnerDrain) -> bool:
            state.waiting.set()
            return original(drain)

        monkeypatch.setattr(OwnerDrain, "_await_launch_outcome", spy)
        return state

    @pytest.mark.parametrize("succeed", [True, False])
    def test_second_caller_reports_the_published_launch_outcome(
        self, monkeypatch: pytest.MonkeyPatch, succeed: bool,
    ) -> None:
        state = self._blocked_launch(monkeypatch, succeed=succeed)
        drain = OwnerDrain(close=[], cancel=[lambda: None], wait=[])
        first = threading.Thread(target=drain.begin_cancellation)
        first.start()
        assert state.entered.wait(10)
        seen: list[bool] = []
        second = threading.Thread(target=lambda: seen.append(drain.begin_cancellation()))
        second.start()
        assert state.waiting.wait(10)  # the second caller waits for the outcome
        state.release.set()
        first.join(10)
        second.join(10)
        assert seen == [succeed]

    def test_concurrent_drain_never_runs_cancellation_twice(self, monkeypatch: pytest.MonkeyPatch) -> None:
        state = self._blocked_launch(monkeypatch, succeed=True)
        runs: list[str] = []
        drain = OwnerDrain(close=[], cancel=[lambda: runs.append("cancel")], wait=[lambda: True])
        first = threading.Thread(target=drain.begin_cancellation)
        first.start()
        assert state.entered.wait(10)
        second = threading.Thread(target=drain.wait_drained)
        second.start()
        assert state.waiting.wait(10)
        state.release.set()
        first.join(10)
        second.join(10)
        assert runs == ["cancel"]
        assert drain.drained is True
