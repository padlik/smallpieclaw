"""Supervisor drain accounting (OpenSpec drain-workers-before-teardown 1.3/1.4).

``wait_drained`` must observe in-flight construction, rejection rollback,
queued terminalization and started-worker cleanup through finish callbacks,
not the presentation registry's terminal status. Synchronization uses
``threading.Event`` barriers only; short ``wait_drained`` timeouts merely
assert "not yet drained".
"""

from __future__ import annotations

import threading
from unittest.mock import MagicMock, patch

import pytest

from sub_agent_registry import get_registry
from sub_agent_supervisor import (
    ORIGIN_ON_DEMAND,
    ORIGIN_SCHEDULED,
    OWNED_CHILD_DRAIN_TIMEOUT_S,
    ExecutionOwnership,
    SubAgentSupervisor,
    SubmissionRequest,
    SupervisionOptions,
    SupervisorStoppingError,
)
from tests.inline_futures import run_inline_future
from tests.test_sub_agent_supervisor import FakeRunner, _HoldRunner

NOT_YET = 0.05  # bounded "still not drained" probe, never used for sync
WAIT = 5.0


@pytest.fixture(autouse=True)
def _clean_registry():
    """Isolate tests from the module-level singleton registry."""
    yield
    reg = get_registry()
    for rec in reg.list_active():
        rec.cancel()
    for rec in reg.list_active():
        reg.unregister(rec.agent_id)


def _request(runner, tmp_path, *, scheduled=False, ownership=None, prompt_registry=None):
    return SubmissionRequest(
        task="t", response_format="text", label="job", context_key=None,
        factory=lambda **_k: runner, factory_kwargs={}, data_dir=str(tmp_path),
        ownership=ownership or ExecutionOwnership(
            ORIGIN_SCHEDULED if scheduled else ORIGIN_ON_DEMAND,
            prompt_id="p-1" if prompt_registry is not None else None,
        ),
        prompt_registry=prompt_registry,
    )


def _in_thread(fn):
    box: dict = {}

    def target():
        try:
            box["result"] = fn()
        except BaseException as exc:  # noqa: BLE001
            box["error"] = exc

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    return thread, box


class TestAdmissionContract:
    def test_idle_supervisor_is_drained(self):
        sup = SubAgentSupervisor(max_subagents=1)
        assert sup.active_work_count() == 0
        assert sup.wait_drained(timeout=0) is True
        sup._pool.shutdown(wait=True)

    def test_close_admission_is_idempotent_and_rejects_before_construction(self, tmp_path):
        sup = SubAgentSupervisor(max_subagents=1)
        sup.close_admission()
        sup.close_admission()
        runner = FakeRunner("sa-late")
        finish = MagicMock()

        with pytest.raises(SupervisorStoppingError):
            sup.submit(_request(runner, tmp_path), SupervisionOptions(finish_cb=finish))

        assert not runner.closed  # never constructed, so nothing to roll back
        assert get_registry().get("sa-late") is None
        finish.assert_not_called()
        assert sup.active_work_count() == 0
        assert sup.wait_drained(timeout=WAIT) is True
        sup._pool.shutdown(wait=True)

    def test_post_close_submit_never_constructs_or_registers(self, tmp_path):
        sup = SubAgentSupervisor(max_subagents=1)
        assert sup.wait_drained(timeout=0) is True
        sup.close_admission()
        factory = MagicMock()
        request = _request(FakeRunner("sa-never"), tmp_path)
        request.factory = factory
        observed: list[int] = []
        real_end = sup._end_inflight_submit

        with patch.object(sup, "_end_inflight_submit",
                          side_effect=lambda: (observed.append(1), real_end())):
            with pytest.raises(SupervisorStoppingError):
                sup.submit(request, SupervisionOptions())

        factory.assert_not_called()
        assert get_registry().get("sa-never") is None
        assert observed == []  # never became in-flight work
        assert sup.active_work_count() == 0
        sup._pool.shutdown(wait=True)

    def test_inline_pool_double_retires_accounting(self, tmp_path):
        sup = SubAgentSupervisor(max_subagents=1)
        with patch.object(sup._pool, "submit", side_effect=run_inline_future):
            out = sup.submit(_request(FakeRunner("sa-inline"), tmp_path), SupervisionOptions())
        assert out["success"]
        assert sup.active_work_count() == 0
        assert sup.wait_drained(timeout=0) is True
        sup._pool.shutdown(wait=True)

    def test_pool_submit_failure_rolls_back_and_retires(self, tmp_path):
        sup = SubAgentSupervisor(max_subagents=1)
        runner = FakeRunner("sa-poolfail")
        with patch.object(sup._pool, "submit", side_effect=RuntimeError("boom")):
            with pytest.raises(RuntimeError):
                sup.submit(_request(runner, tmp_path), SupervisionOptions())
        assert runner.closed
        assert sup.wait_drained(timeout=0) is True
        sup._pool.shutdown(wait=True)


class TestFinalHandoffRace:
    """1.3: stop begins while a submission is at its final handoff."""

    def _blocked_submit(self, sup, runner, tmp_path, options):
        at_handoff, release = threading.Event(), threading.Event()
        registry = MagicMock()

        def associate(*_a):
            at_handoff.set()
            assert release.wait(WAIT)

        registry.associate_sub_agent.side_effect = associate
        request = _request(runner, tmp_path, prompt_registry=registry)
        thread, box = _in_thread(lambda: sup.submit(request, options))
        assert at_handoff.wait(WAIT)
        return thread, box, release, registry

    def test_close_during_handoff_rejects_with_rollback_and_is_observed(self, tmp_path):
        sup = SubAgentSupervisor(max_subagents=1)
        runner = FakeRunner("sa-race")
        close_hold, closing = threading.Event(), threading.Event()

        def close():
            closing.set()
            assert close_hold.wait(WAIT)
            runner.closed = True

        runner.close = close
        finish = MagicMock()
        thread, box, release, registry = self._blocked_submit(
            sup, runner, tmp_path, SupervisionOptions(finish_cb=finish)
        )

        assert sup.active_work_count() == 1
        sup.close_admission()
        assert sup.wait_drained(timeout=NOT_YET) is False
        release.set()
        assert closing.wait(WAIT)
        # Rollback still running: drain must not complete.
        assert sup.wait_drained(timeout=NOT_YET) is False
        close_hold.set()
        thread.join(WAIT)

        assert isinstance(box.get("error"), SupervisorStoppingError)
        assert runner.closed
        registry.remove_sub_agent.assert_called_once_with("p-1", "sa-race")
        assert get_registry().get("sa-race") is None
        finish.assert_not_called()
        assert sup.wait_drained(timeout=WAIT) is True
        assert sup.active_work_count() == 0
        sup._pool.shutdown(wait=True)

    def test_accepted_before_close_is_tracked_until_cleanup(self, tmp_path):
        sup = SubAgentSupervisor(max_subagents=1)
        runner = _HoldRunner("sa-tracked")
        finished = threading.Event()
        thread, box, release, _registry = self._blocked_submit(
            sup, runner, tmp_path, SupervisionOptions(finish_cb=lambda _t: finished.set())
        )
        release.set()
        thread.join(WAIT)
        assert box["result"]["success"]
        sup.close_admission()
        assert runner.started.wait(WAIT)
        assert sup.wait_drained(timeout=NOT_YET) is False
        runner.hold.set()
        assert sup.wait_drained(timeout=WAIT) is True
        assert finished.is_set()
        sup._pool.shutdown(wait=True)


class TestStartedWorkerCleanup:
    """1.4: terminal status is published but cleanup is still running."""

    def _held_after_publication(self, tmp_path, ownership=None):
        sup = SubAgentSupervisor(max_subagents=1)
        runner = FakeRunner("sa-clean")
        events: list[str] = []
        published, hold = threading.Event(), threading.Event()

        def completion(_c):
            events.append("completion")
            published.set()
            assert hold.wait(WAIT)

        runner.close = lambda: events.append("close")
        finish = MagicMock(side_effect=lambda _t: events.append("finish"))
        options = SupervisionOptions(finish_cb=finish, completion_cb=completion)
        sup.submit(_request(runner, tmp_path, scheduled=ownership is None,
                            ownership=ownership), options)
        return sup, runner, events, published, hold, finish

    def test_drain_waits_past_terminal_status_for_close_and_finish(self, tmp_path):
        sup, runner, events, published, hold, finish = self._held_after_publication(tmp_path)
        assert published.wait(WAIT)
        rec = get_registry().get(runner.agent_id)
        assert rec.status == "done" and rec._result_event.is_set()
        assert events == ["completion"]

        # Bounded shutdown returns (registry shows terminal) without retiring work.
        sup.shutdown(graceful_timeout=0.1)
        assert sup.wait_drained(timeout=NOT_YET) is False
        assert sup.active_work_count() == 1

        hold.set()
        assert sup.wait_drained(timeout=WAIT) is True
        assert events == ["completion", "close", "finish"]
        finish.assert_called_once()
        assert sup.active_work_count() == 0

    def test_turn_drain_window_does_not_retire_daemon_accounting(self, tmp_path):
        assert OWNED_CHILD_DRAIN_TIMEOUT_S == 180.0
        ownership = ExecutionOwnership(ORIGIN_ON_DEMAND, owner_turn_id="turn-1")
        sup = SubAgentSupervisor(max_subagents=1)
        runner = _HoldRunner("sa-owned")
        sup.submit(_request(runner, tmp_path, ownership=ownership), SupervisionOptions())
        assert runner.started.wait(WAIT)

        errors = sup.drain_owned_children("turn-1", cancel=False, timeout=0)
        assert errors and "still draining" in errors[0]
        assert sup.wait_drained(timeout=NOT_YET) is False

        runner.hold.set()
        assert sup.wait_drained(timeout=WAIT) is True
        sup._pool.shutdown(wait=True)


class TestQueuedTerminalization:
    def test_queued_entry_cleanup_is_observed_and_queue_first(self, tmp_path):
        sup = SubAgentSupervisor(max_subagents=1)
        blocker, queued = _HoldRunner("sa-block"), _HoldRunner("sa-queued")
        events: list[str] = []
        in_completion, hold = threading.Event(), threading.Event()

        def completion(c):
            if c.agent_id == "sa-queued":
                events.append("queued-completion")
                in_completion.set()
                assert hold.wait(WAIT)

        queued.close = lambda: events.append("queued-close")
        finish = MagicMock(side_effect=lambda _t: events.append("finish"))
        options = SupervisionOptions(finish_cb=finish, completion_cb=completion)
        sup.submit(_request(blocker, tmp_path, scheduled=True), options)
        assert blocker.started.wait(WAIT)
        sup.submit(_request(queued, tmp_path, scheduled=True), options)
        assert sup.active_work_count() == 2

        thread, box = _in_thread(lambda: sup.shutdown(graceful_timeout=0.1))
        assert in_completion.wait(WAIT)
        # Queued entry already left _entries; it is still being finalized.
        assert sup.wait_drained(timeout=NOT_YET) is False
        hold.set()
        thread.join(WAIT)
        assert "error" not in box
        assert events[:3] == ["queued-completion", "queued-close", "finish"]
        assert queued.run_calls == 0
        # Started blocker ignores cancellation: still undrained after shutdown.
        assert sup.active_work_count() == 1
        assert sup.wait_drained(timeout=NOT_YET) is False
        blocker.hold.set()
        assert sup.wait_drained(timeout=WAIT) is True
        assert finish.call_count == 2
        sup._pool.shutdown(wait=True)


class _FaultAfterAcceptRunner(_HoldRunner):
    """Runner whose ``model_id`` faults once the handoff has been accepted."""

    def __init__(self, agent_id: str) -> None:
        super().__init__(agent_id)
        self._model_reads = 0

    @property
    def model_id(self) -> str:
        self._model_reads += 1
        if self._model_reads > 1:  # first read is the spawn log line
            raise RuntimeError("post-acceptance fault")
        return "m"

    @model_id.setter
    def model_id(self, _value: str) -> None:
        """Ignore the base-class assignment."""


class TestExplicitHandoffTransfer:
    def test_fault_after_accepted_handoff_keeps_worker_counted_once(self, tmp_path):
        sup = SubAgentSupervisor(max_subagents=1)
        runner = _FaultAfterAcceptRunner("sa-handoff")

        with pytest.raises(RuntimeError, match="post-acceptance fault"):
            sup.submit(_request(runner, tmp_path), SupervisionOptions())

        assert runner.started.wait(WAIT)
        assert sup.active_work_count() == 1  # the live worker, not 0 (double decrement)
        assert sup.wait_drained(timeout=NOT_YET) is False
        runner.hold.set()
        assert sup.wait_drained(timeout=WAIT) is True
        assert sup.active_work_count() == 0
        sup._pool.shutdown(wait=True)


# ---------------------------------------------------------------------------
# bound-mcp-tool-requests 5.2 — owner isolation and handle-carrying drains
# ---------------------------------------------------------------------------

class TestMcpUncertaintyOwnerIsolation:
    """A scheduled run is isolated from a latched operator turn's state."""

    def test_scheduled_run_completes_normally_while_a_turn_is_latched(self, tmp_path):
        from mcp_uncertainty import McpUncertainty
        from sub_agent_registry import SOURCE_SCHEDULED

        turn_handle = McpUncertainty()
        turn_handle._latch_from_settlement()  # an operator turn latched elsewhere
        runner = FakeRunner("sa-job", result="job done normally")
        sup = SubAgentSupervisor()
        request = SubmissionRequest(
            task="t", response_format="text", label="job", context_key=None,
            factory=lambda **_k: runner, factory_kwargs={}, data_dir=str(tmp_path),
            ownership=ExecutionOwnership(ORIGIN_SCHEDULED),
        )
        options = SupervisionOptions(source=SOURCE_SCHEDULED, job_tag="job", notify=False)
        with patch.object(sup._pool, "submit", side_effect=run_inline_future):
            res = sup.submit(request, options)
        assert res["success"] is True
        assert runner._done_event.wait(WAIT)
        record = get_registry().get_completed(runner.agent_id)
        assert record is not None
        assert record.status == "done"
        assert record.result == "job done normally"
        # The latched turn state is untouched by the scheduled run.
        assert turn_handle.latched is True
        sup._pool.shutdown(wait=True)

    def test_scheduled_ownership_rejects_sharing_a_turn_handle(self):
        from mcp_uncertainty import McpUncertainty

        with pytest.raises(ValueError):
            ExecutionOwnership(ORIGIN_SCHEDULED, mcp_uncertainty=McpUncertainty())

    def test_turn_drain_with_handle_keeps_accounting_and_resolves_requests(self, tmp_path):
        """Drain accounting is unchanged when the child carries a turn handle."""
        from mcp_client import _ToolRequest
        from mcp_uncertainty import McpUncertainty

        handle = McpUncertainty()
        ownership = ExecutionOwnership(
            ORIGIN_ON_DEMAND, owner_turn_id="turn-drain", mcp_uncertainty=handle,
        )
        sup = SubAgentSupervisor(max_subagents=1)
        runner = _HoldRunner("sa-drain")
        # The child's live request carries the child's own cancellation signal.
        req = _ToolRequest(
            "mcp_tool", {}, server="srv", owner=handle,
            cancel_event=runner._cancel_event,
        )
        assert req.try_commit_handoff(lambda: True) is True
        handle.register(req)
        sup.submit(_request(runner, tmp_path, ownership=ownership), SupervisionOptions())
        assert runner.started.wait(WAIT)

        errors = sup.drain_owned_children("turn-drain", cancel=True, timeout=0)
        # The drain's cancellation resolved the dispatched request as may have run.
        assert req.future.done()
        settled = req.future.result()
        assert settled["success"] is False
        assert settled.get("error_type") == "mcp_may_have_run"
        assert handle.latched is True
        # Accounting is unchanged: the stuck child is reported as still draining.
        assert errors and "still draining" in errors[0]
        assert sup.wait_drained(timeout=NOT_YET) is False

        runner.hold.set()
        assert sup.wait_drained(timeout=WAIT) is True
        sup._pool.shutdown(wait=True)
