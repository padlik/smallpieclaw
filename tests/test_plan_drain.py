"""Drain accounting for plan step and diagnostic workers (drain-workers-before-teardown 1.5)."""

from __future__ import annotations

import threading
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import execution_plan
from execution_plan import ExecutionPlan, PlanExecutor, PlanStep, PlanWorkTracker


def _ctx() -> SimpleNamespace:
    return SimpleNamespace(
        trace_id="r-00000000", short_term=None, working=None, cancel_event=None,
        builtin_executor=None,
    )


class _Runner:
    """Runner whose run and close block on events."""

    def __init__(self, label: str, run_release: threading.Event,
                 close_release: threading.Event, started: threading.Event,
                 result: str = "ok") -> None:
        self.label = label
        self.agent_id = f"id-{label}"
        self._run_release = run_release
        self._close_release = close_release
        self._started = started
        self._result = result
        self.closed = threading.Event()

    def run(self, _task: str) -> str:
        self._started.set()
        self._run_release.wait(10)
        return self._result

    def cancel(self) -> None:
        """Ignore cancellation (uncooperative worker)."""

    def close(self) -> None:
        self._close_release.wait(10)
        self.closed.set()


@pytest.fixture(autouse=True)
def _no_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(execution_plan, "register_run", lambda *_a, **_k: None)
    monkeypatch.setattr(execution_plan, "deregister_run", lambda *_a, **_k: None)
    monkeypatch.setattr(execution_plan, "_CANCELLATION_GRACE_SECONDS", 0.01)


class _CountingTracker(PlanWorkTracker):
    """Tracker that counts releases to prove exactly-once retirement."""

    def __init__(self) -> None:
        super().__init__()
        self.releases = 0

    def release(self) -> None:
        self.releases += 1
        super().release()


def _plan(timeout: int = 300) -> ExecutionPlan:
    return ExecutionPlan(
        description="d", steps=[PlanStep(id="s1", tool="shell", args={})], timeout=timeout,
    )


class TestTracker:
    def test_idle_tracker_is_drained(self) -> None:
        tracker = PlanWorkTracker()
        assert tracker.active_work_count() == 0
        assert tracker.wait_drained(timeout=0) is True

    def test_admit_release_and_close(self) -> None:
        tracker = PlanWorkTracker()
        assert tracker.try_admit() is True
        assert tracker.active_work_count() == 1
        assert tracker.wait_drained(timeout=0) is False
        tracker.close_admission()
        tracker.close_admission()  # idempotent
        assert tracker.try_admit() is False
        tracker.release()
        assert tracker.wait_drained(timeout=0) is True


class TestPlanDrain:
    def test_worker_outlives_parent_timeout_until_cleanup(self) -> None:
        """Parent returns on timeout; the drain waits for the step's close."""
        run_release, close_release = threading.Event(), threading.Event()
        started = threading.Event()
        runner = _Runner("plan-s1", run_release, close_release, started)
        tracker = PlanWorkTracker()
        executor = PlanExecutor(sub_agent_factory=lambda **_k: runner, work_tracker=tracker)

        parent_cancel = threading.Event()
        ctx = _ctx()
        ctx.cancel_event = parent_cancel
        out: dict = {}
        t = threading.Thread(target=lambda: out.update(executor.execute(_plan(), ctx)))
        t.start()
        assert started.wait(5)
        parent_cancel.set()
        t.join(10)
        assert not t.is_alive()  # parent returned while worker still runs
        assert out["success"] is False
        assert tracker.active_work_count() == 1
        tracker.close_admission()
        assert tracker.wait_drained(timeout=0.05) is False
        run_release.set()  # run finishes; close still blocked
        assert tracker.wait_drained(timeout=0.05) is False
        close_release.set()
        assert tracker.wait_drained(timeout=10) is True
        assert runner.closed.is_set()

    def test_closed_admission_refuses_step_with_failure_outcome(self) -> None:
        factory = MagicMock()
        tracker = PlanWorkTracker()
        tracker.close_admission()
        executor = PlanExecutor(sub_agent_factory=factory, work_tracker=tracker)
        result = executor.execute(_plan(), _ctx())
        assert result["success"] is False
        assert result["results"]["s1"]["success"] is False
        factory.assert_not_called()
        assert tracker.active_work_count() == 0

    def test_launch_failure_rolls_back_admission(self, monkeypatch: pytest.MonkeyPatch) -> None:
        tracker = PlanWorkTracker()
        executor = PlanExecutor(sub_agent_factory=MagicMock(), work_tracker=tracker)

        class _BadPool:
            def __init__(self, *_a: object, **_k: object) -> None: ...
            def submit(self, *_a: object, **_k: object) -> None:
                raise RuntimeError("cannot schedule new futures")
            def shutdown(self, *_a: object, **_k: object) -> None: ...

        monkeypatch.setattr(execution_plan, "ThreadPoolExecutor", _BadPool)
        with pytest.raises(RuntimeError):
            executor.execute(_plan(), _ctx())
        assert tracker.active_work_count() == 0

    def test_diagnostic_held_in_cleanup_keeps_drain_open(self) -> None:
        """A diagnostic runner's close is covered by the step's accounting."""
        close_release = threading.Event()
        diag_started = threading.Event()
        set_ev = threading.Event()
        set_ev.set()
        step_runner = MagicMock(label="plan-s1", agent_id="a")
        step_runner.run.return_value = '{"success": false, "error": "x", "error_type": "fatal"}'
        diag = _Runner("diagnose-s1", set_ev, close_release, diag_started, "analysis")

        def factory(**kwargs: object) -> object:
            return diag if str(kwargs["label"]).startswith("diagnose") else step_runner

        tracker = PlanWorkTracker()
        executor = PlanExecutor(sub_agent_factory=factory, work_tracker=tracker)
        done = threading.Event()
        threading.Thread(target=lambda: (executor.execute(_plan(), _ctx()), done.set())).start()
        assert diag_started.wait(5)
        assert tracker.wait_drained(timeout=0.05) is False
        close_release.set()
        assert done.wait(10)
        assert tracker.wait_drained(timeout=10) is True

    def test_closed_admission_refuses_new_diagnostic(self) -> None:
        tracker = PlanWorkTracker()
        labels: list[str] = []
        step_runner = MagicMock(label="plan-s1", agent_id="a")

        def run(_task: str) -> str:
            tracker.close_admission()  # stop begins while the step runs
            return '{"success": false, "error": "x", "error_type": "fatal"}'

        step_runner.run.side_effect = run

        def factory(**kwargs: object) -> object:
            labels.append(str(kwargs["label"]))
            return step_runner

        result = PlanExecutor(sub_agent_factory=factory, work_tracker=tracker).execute(
            _plan(), _ctx(),
        )
        assert labels == ["plan-s1"]
        assert result["results"]["s1"]["diagnosis"].startswith(
            "Diagnostic analysis unavailable"
        )
        assert tracker.wait_drained(timeout=10) is True

    def test_queued_step_cancelled_before_start_retires_exactly_once(self) -> None:
        """A step future cancelled in _run_batch's pool before starting must not leak."""
        run_release, close_release = threading.Event(), threading.Event()
        close_release.set()
        started = threading.Event()
        runners: list[_Runner] = []

        def factory(**kwargs: object) -> _Runner:
            r = _Runner(str(kwargs["label"]), run_release, close_release, started)
            runners.append(r)
            return r

        tracker = _CountingTracker()
        plan = ExecutionPlan(
            description="d",
            steps=[PlanStep(id="s1", tool="shell", args={}),
                   PlanStep(id="s2", tool="shell", args={})],
        )
        executor = PlanExecutor(max_concurrent=1, sub_agent_factory=factory, work_tracker=tracker)
        parent_cancel = threading.Event()
        ctx = _ctx()
        ctx.cancel_event = parent_cancel
        out: dict = {}
        t = threading.Thread(target=lambda: out.update(executor.execute(plan, ctx)))
        t.start()
        assert started.wait(5)
        with tracker._cond:  # s2 admitted, queued behind s1 (condition wait, no sleep)
            assert tracker._cond.wait_for(lambda: tracker._active == 2, timeout=5)
        parent_cancel.set()
        t.join(10)
        assert not t.is_alive()
        assert len(runners) == 1  # s2 never started
        assert tracker.active_work_count() == 1  # only the running s1 remains
        run_release.set()
        assert tracker.wait_drained(timeout=10) is True
        assert tracker.releases == 2
        assert out["results"]["s2"]["success"] is False

    def test_submit_failure_and_completion_release_exactly_once(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        tracker = _CountingTracker()
        runner = MagicMock(label="plan-s1", agent_id="a")
        runner.run.return_value = "hello"
        PlanExecutor(sub_agent_factory=lambda **_k: runner, work_tracker=tracker).execute(
            _plan(), _ctx(),
        )
        assert tracker.releases == 1 and tracker.active_work_count() == 0

        class _BadPool:
            def __init__(self, *_a: object, **_k: object) -> None: ...
            def submit(self, *_a: object, **_k: object) -> None:
                raise RuntimeError("cannot schedule new futures")
            def shutdown(self, *_a: object, **_k: object) -> None: ...

        monkeypatch.setattr(execution_plan, "ThreadPoolExecutor", _BadPool)
        with pytest.raises(RuntimeError):
            PlanExecutor(sub_agent_factory=MagicMock(), work_tracker=tracker).execute(
                _plan(), _ctx(),
            )
        assert tracker.releases == 2 and tracker.active_work_count() == 0

    def test_default_executor_without_tracker_unchanged(self) -> None:
        runner = MagicMock(label="plan-s1", agent_id="a")
        runner.run.return_value = "hello"
        result = PlanExecutor(sub_agent_factory=lambda **_k: runner).execute(_plan(), _ctx())
        assert result["success"] is True


# ---------------------------------------------------------------------------
# bound-mcp-tool-requests 6.3 — drain accounting with latched uncertainty
# ---------------------------------------------------------------------------

class TestUncertainPlanDrain:
    def test_uncertain_step_drain_accounting_unchanged(self) -> None:
        """A latched step keeps exactly-once tracker retirement through its cleanup."""
        import json

        from mcp_uncertainty import McpUncertainty
        from outcome_utils import MCP_MAY_HAVE_RUN_TEXT, mcp_uncertain_result

        handle = McpUncertainty()
        close_release = threading.Event()
        started = threading.Event()
        tracker = _CountingTracker()

        class _LatchedRunner(_Runner):
            def run(self, _task: str) -> str:
                self._started.set()
                handle._latch_from_settlement()
                return mcp_uncertain_result()

        runner = _LatchedRunner("plan-s1", threading.Event(), close_release, started)
        executor = PlanExecutor(
            sub_agent_factory=lambda **_k: runner,
            work_tracker=tracker,
            mcp_uncertainty=handle,
        )

        out: dict = {}
        thread = threading.Thread(target=lambda: out.update(executor.execute(_plan(), _ctx())))
        thread.start()
        assert started.wait(10)
        thread.join(10)
        assert not thread.is_alive()  # the plan returned while cleanup is held
        assert out["success"] is False
        assert handle.latched is True
        assert MCP_MAY_HAVE_RUN_TEXT in json.dumps(out)
        # Accounting unchanged: the worker is still held in its own cleanup.
        assert tracker.active_work_count() == 1
        assert tracker.wait_drained(timeout=0.05) is False
        close_release.set()
        assert tracker.wait_drained(timeout=10) is True
        assert tracker.releases == 1
