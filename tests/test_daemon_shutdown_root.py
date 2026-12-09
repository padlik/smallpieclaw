"""Root daemon drain and ordered teardown through the actual ``main._run``.

drain-workers-before-teardown tasks 2.2 (root side), 2.4 and 2.5. The root
runs on a helper thread under the real PID lock (as ``main()`` holds it);
covered work is held with event barriers at the agent request boundary
(``agent_controller.react_loop``) or a sub-agent product's cleanup.
"""

from __future__ import annotations

import shutil
import threading
import re
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import agent_controller
import agent_logging
import daemon_shutdown
import execution_plan
import main as main_mod
from daemon_shutdown import (
    OVERDUE_WARNING,
    UNCONFIRMED_ERROR,
    DrainUnconfirmedError,
    ShutdownRequest,
)
from sub_agent_registry import get_registry
from sub_agent_supervisor import (
    ORIGIN_ON_DEMAND,
    ExecutionOwnership,
    SubmissionRequest,
    SupervisionOptions,
)
from tests.root_startup_harness import (
    GRAPH_HOST,
    INVALID_SAVED,
    SCHEDULED_TAG,
    RootHarness,
    scheduled_job_toml,
)
from tests.test_main import (
    _GRAPH_TEXT,
    _STOP_TIMEOUT_MESSAGE,
    _assert_failed_shutdown_retained,
    _log_rows,
    _serve_graph_worker,
)
from tests.test_sub_agent_supervisor import FakeRunner

_WAIT = 10


@pytest.fixture
def root(tmp_xdg: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[RootHarness]:
    """Real scheduler and logging; teardown spies record conversation save and scratch removal."""
    harness = RootHarness(tmp_xdg, monkeypatch, real_scheduler=True, real_logging=True)
    harness.shutdown = ShutdownRequest()
    save = main_mod._save_conversation

    def save_spy(*args: Any, **kwargs: Any) -> None:
        harness.events.append("conversation:save")
        save(*args, **kwargs)

    rmtree = shutil.rmtree

    def rmtree_spy(path: Any, *args: Any, **kwargs: Any) -> None:
        if "nsjail-tmp-" in str(path):
            harness.events.append("scratch:remove")
        rmtree(path, *args, **kwargs)

    monkeypatch.setattr(main_mod, "_save_conversation", save_spy)
    monkeypatch.setattr(shutil, "rmtree", rmtree_spy)
    yield harness
    harness.shutdown.mark_drained()
    harness.finish_graph_hygiene()
    for record in get_registry().list_active():
        record.cancel()
        get_registry().unregister(record.agent_id)


class _Barrier:
    """Request-boundary barrier: the loop enters, then holds until released."""

    def __init__(self) -> None:
        self.entered = threading.Event()
        self.release = threading.Event()
        self.contexts: list[Any] = []

    def loop(self, ctx: Any, goal: str, *args: Any, **kwargs: Any) -> str:
        self.contexts.append(ctx)
        self.entered.set()
        assert self.release.wait(_WAIT), "barrier never released"
        return "held-answer"


class _RootThread:
    """Run ``main._run`` under the real PID lock on a helper thread."""

    def __init__(self, root: RootHarness, **start: Any) -> None:
        self.root = root
        self.error: list[BaseException] = []
        self.thread = threading.Thread(target=self._target, kwargs=start, daemon=True)

    def _target(self, **start: Any) -> None:
        try:
            with main_mod._PidFileLock(str(self.root.paths.pid_file)):
                self.root.start(**start)
        except BaseException as exc:  # noqa: BLE001 — re-raised by join()
            self.error.append(exc)

    def start(self) -> "_RootThread":
        self.thread.start()
        return self

    def join(self) -> None:
        self.thread.join(_WAIT)
        assert not self.thread.is_alive(), "root did not finish its teardown"
        if self.error:
            raise self.error[0]


def _drain_entered(monkeypatch: pytest.MonkeyPatch) -> threading.Event:
    """Delegating spy: set when the root begins waiting on its owners."""
    entered = threading.Event()
    original = daemon_shutdown.OwnerDrain.wait_drained

    def spy(drain: daemon_shutdown.OwnerDrain) -> None:
        entered.set()
        original(drain)

    monkeypatch.setattr(daemon_shutdown.OwnerDrain, "wait_drained", spy)
    return entered


def _competing_lock_refused(root: RootHarness) -> bool:
    """True when a second acquisition of the daemon PID lock is refused."""
    try:
        with main_mod._PidFileLock(str(root.paths.pid_file)):
            return False
    except SystemExit:
        return True


def _scratch_dirs(root: RootHarness) -> list[Path]:
    return list((root.tmp_path / "system-tmp").glob("nsjail-tmp-*"))


def _messages(root: RootHarness) -> list[str]:
    return [row["msg"] or "" for row in _log_rows(root)]


def _assert_held_state(root: RootHarness) -> None:
    """While covered work is live: no teardown, lock held, dependencies open."""
    for absent in ("conversation:save", "scratch:remove", "log_store:shutdown"):
        assert absent not in root.events, absent
    assert _scratch_dirs(root), "session scratch removed while work was live"
    assert _competing_lock_refused(root)
    assert root.root_embedding._http.is_closed is False
    refused = root.scheduler.run_now(SCHEDULED_TAG)
    assert refused["success"] is False and "stopping" in refused["error"]
    assert "Agent stopped." not in _messages(root)


def _assert_single_teardown(root: RootHarness) -> None:
    """Telegram retired first, one conversation save and scratch removal, logging last."""
    events = root.events
    for name in ("conversation:save", "scratch:remove", "log_store:shutdown"):
        assert events.count(name) == 1, (name, events)
    order = [events.index(n) for n in (
        "telegram:run:returned", "conversation:save", "scratch:remove", "log_store:shutdown",
    )]
    assert order == sorted(order), events
    assert events[-1] == "log_store:shutdown", events
    assert _scratch_dirs(root) == []
    assert _messages(root).count("Agent stopped.") == 1
    assert _competing_lock_refused(root) is False  # lock released after teardown


def _submit_cleanup_held_worker(
    root: RootHarness, ownership: Any = None,
) -> SimpleNamespace:
    """Accept one sub-agent whose run returns at once but whose close is held."""
    held = SimpleNamespace(
        run_returned=threading.Event(), close_entered=threading.Event(), release=threading.Event(),
    )
    runner = FakeRunner(agent_id="sa-cleanup")
    run = runner.run

    def run_spy(task: str) -> str:
        result = run(task)
        held.run_returned.set()
        return result

    runner.run = run_spy

    def close() -> None:
        held.close_entered.set()
        assert held.release.wait(_WAIT), "cleanup barrier never released"

    runner.close = close
    request = SubmissionRequest(
        task="t", response_format="text", label="probe", context_key=None,
        factory=lambda **_k: runner, factory_kwargs={}, data_dir=str(root.tmp_path),
        ownership=ownership or ExecutionOwnership(ORIGIN_ON_DEMAND),
    )
    root.builtin._supervisor.submit(request, SupervisionOptions())
    return held


# ---------------------------------------------------------------------------
# 2.2 — root turn racing the stop request
# ---------------------------------------------------------------------------

def test_root_turn_admitted_after_stop_starts_cancelled(
    root: RootHarness, monkeypatch: pytest.MonkeyPatch,
) -> None:
    barrier = _Barrier()
    barrier.release.set()
    monkeypatch.setattr(agent_controller, "react_loop", barrier.loop)
    results: list[str] = []

    def hold(started: RootHarness) -> None:
        started.shutdown.request()
        results.append(started.agent_handler(1, "late turn", None, trace_id="r-0000abcd"))

    root.start(hold=hold)
    assert results == ["⚠️ Task stopped by operator."]
    assert barrier.contexts == []  # the run never reached the request boundary


def test_root_hands_telegram_its_stop_request_and_owner_drain(root: RootHarness) -> None:
    root.start()
    assert root.telegram.kwargs["shutdown"] is root.shutdown
    assert isinstance(root.telegram_run_kwargs["drain"], daemon_shutdown.OwnerDrain)


# ---------------------------------------------------------------------------
# 2.4 — owner drain gates ordered teardown
# ---------------------------------------------------------------------------

_ONCE_TAG = SCHEDULED_TAG  # the tag _assert_held_state probes


def _once_job_toml(tag: str = _ONCE_TAG) -> str:
    """Return one far-future once job with ``notify = false``."""
    return (
        f"[jobs.{tag}]\nenabled = true\nschedule = \"once\"\nrun_at = \"03:17\"\n"
        'task = "scheduled root probe"\nnotify = false\n'
    )


class _DispatcherHold:
    """Hold the real dispatcher at its final post-handoff persistence.

    Wraps ``Scheduler._remove_once_job`` (the once job's state + TOML commit,
    run on the dispatcher thread after the child was handed off) and
    ``Scheduler.wait_drained``; both delegate to the real methods.
    """

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.at_persist = threading.Event()
        self.release = threading.Event()
        self.persisted = threading.Event()
        self.wait_entered = threading.Event()
        self.wait_returned_while_held: list[bool] = []
        remove = main_mod.Scheduler._remove_once_job
        wait = main_mod.Scheduler.wait_drained
        hold = self

        def held_remove(sched: Any, tag: str) -> None:
            hold.at_persist.set()
            assert hold.release.wait(_WAIT), "dispatcher barrier never released"
            remove(sched, tag)
            hold.persisted.set()

        def wait_spy(sched: Any, timeout: float | None = None) -> bool:
            hold.wait_entered.set()
            result = wait(sched, timeout)
            # A proof that returns before the held dispatcher persisted is the regression.
            hold.wait_returned_while_held.append(not hold.persisted.is_set())
            return result

        monkeypatch.setattr(main_mod.Scheduler, "_remove_once_job", held_remove)
        monkeypatch.setattr(main_mod.Scheduler, "wait_drained", wait_spy)


def test_teardown_waits_for_an_active_scheduled_dispatch(
    root: RootHarness, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A dispatcher still persisting after its child finished keeps teardown and the lock."""
    barrier = _Barrier()
    barrier.release.set()  # the scheduled child completes on its own
    monkeypatch.setattr(agent_controller, "react_loop", barrier.loop)
    hold = _DispatcherHold(monkeypatch)

    def started(running: RootHarness) -> None:
        running.registry.refresh()
        launched = running.scheduler.run_now(_ONCE_TAG)
        assert launched["success"] is True, launched
        assert hold.at_persist.wait(_WAIT), "dispatcher never reached post-handoff persistence"
        assert barrier.entered.wait(_WAIT), "the job was not handed to a child"
        # The child (run, close, finish callback) has fully completed.
        assert running.builtin._supervisor.wait_drained(timeout=_WAIT) is True
        assert running.builtin._supervisor.active_work_count() == 0
        running.shutdown.request()

    runner = _RootThread(root, hold=started, scheduler_toml=_once_job_toml()).start()
    try:
        assert hold.wait_entered.wait(_WAIT), "daemon never reached the scheduler wait"
        scheduler = root.scheduler
        poller = scheduler._thread
        assert poller is None or not poller.is_alive()  # the poller retired separately
        assert scheduler.active_work_count() == 1  # exactly the held dispatcher
        assert root.builtin._supervisor.active_work_count() == 0
        assert not hold.persisted.is_set()
        _assert_held_state(root)
        scratch = _scratch_dirs(root)
        probe = scratch[0] / "still-usable"
        probe.write_text("ok", encoding="utf-8")  # scratch remains usable
        assert probe.read_text(encoding="utf-8") == "ok"
        assert hold.wait_returned_while_held == []  # the scheduler proof is still pending
    finally:
        hold.release.set()
        barrier.release.set()
    runner.join()
    assert hold.persisted.is_set()
    assert hold.wait_returned_while_held == [False]
    assert _ONCE_TAG not in root.scheduler._jobs_meta  # once-job semantics preserved
    _assert_single_teardown(root)


def test_teardown_waits_for_a_terminal_worker_still_cleaning_up(
    root: RootHarness, monkeypatch: pytest.MonkeyPatch,
) -> None:
    drain_entered = _drain_entered(monkeypatch)
    held: list[SimpleNamespace] = []

    def hold(started: RootHarness) -> None:
        held.append(_submit_cleanup_held_worker(started))
        assert held[0].close_entered.wait(_WAIT), "worker never reached cleanup"
        assert held[0].run_returned.is_set()  # the worker's result is final; cleanup is held
        started.shutdown.request()

    runner = _RootThread(root, hold=hold, scheduler_toml=scheduled_job_toml(None)).start()
    try:
        assert drain_entered.wait(_WAIT)
        assert root.builtin._supervisor.active_work_count() == 1
        _assert_held_state(root)
    finally:
        if held:
            held[0].release.set()
    runner.join()
    _assert_single_teardown(root)


# ---------------------------------------------------------------------------
# 2.5 — overdue observation never forces shutdown
# ---------------------------------------------------------------------------

def _assert_overdue_held(root: RootHarness) -> None:
    assert root.shutdown.wait_overdue(_WAIT), "overdue drain was never reported"
    root.shutdown.request()
    root.shutdown.on_signal(2, None)  # a repeated Ctrl-C does not escalate
    _assert_held_state(root)
    assert _messages(root).count(OVERDUE_WARNING) == 1


def test_overdue_blocked_handler_keeps_lock_and_dependencies_until_it_finishes(
    root: RootHarness, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(daemon_shutdown, "_DRAIN_OVERDUE_SECONDS", 0.0)
    barrier = _Barrier()
    monkeypatch.setattr(agent_controller, "react_loop", barrier.loop)

    def hold(started: RootHarness) -> None:
        turn = threading.Thread(
            target=lambda: started.agent_handler(1, "long turn", None, trace_id="r-0000beef"),
            daemon=True,
        )
        turn.start()
        assert barrier.entered.wait(_WAIT), "root turn never started"
        started.shutdown.request()
        # Plays the Telegram quiesce contract (tests/test_telegram_lifecycle.py):
        # close every owner's admission, then drain admitted handlers.
        started.telegram_run_kwargs["drain"].close_admission()
        turn.join(_WAIT)
        assert not turn.is_alive(), "blocked handler was never released"

    runner = _RootThread(root, hold=hold, scheduler_toml=scheduled_job_toml(None)).start()
    try:
        _assert_overdue_held(root)
    finally:
        barrier.release.set()
    runner.join()
    _assert_single_teardown(root)
    assert _messages(root).count(OVERDUE_WARNING) == 1


def test_overdue_blocked_cleanup_keeps_lock_and_dependencies_until_it_finishes(
    root: RootHarness, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(daemon_shutdown, "_DRAIN_OVERDUE_SECONDS", 0.0)
    held: list[SimpleNamespace] = []

    def hold(started: RootHarness) -> None:
        held.append(_submit_cleanup_held_worker(started))
        assert held[0].close_entered.wait(_WAIT), "worker never reached cleanup"
        started.shutdown.request()

    runner = _RootThread(root, hold=hold, scheduler_toml=scheduled_job_toml(None)).start()
    try:
        _assert_overdue_held(root)
    finally:
        if held:
            held[0].release.set()
    runner.join()
    _assert_single_teardown(root)
    assert _messages(root).count(OVERDUE_WARNING) == 1


def test_overdue_policy_does_not_extend_the_graph_writer_finite_stop(
    tmp_xdg: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Covered workers drained; a blocked graph worker still fails its own finite stop."""
    monkeypatch.setattr(daemon_shutdown, "_DRAIN_OVERDUE_SECONDS", 0.0)
    root = RootHarness(tmp_xdg, monkeypatch, real_graph_writer=True, real_logging=True)
    root.shutdown = ShutdownRequest()
    barrier = _serve_graph_worker(root, monkeypatch, block_host=GRAPH_HOST)
    root.graph_stop_timeout = 0.05

    def hold(started: RootHarness) -> None:
        writer = started.graph_writer
        writer.enqueue(_GRAPH_TEXT, user_id="graph-user", source="chat")
        writer.flush()
        assert barrier.entered.wait(_WAIT), "graph worker never reached the extraction barrier"
        started.shutdown.request()

    try:
        with pytest.raises(RuntimeError, match=re.escape(_STOP_TIMEOUT_MESSAGE)):
            root.start(saved_default=INVALID_SAVED, graph_enabled=True, hold=hold)
        assert [used for _requested, used in root.graph_stop_calls] == [0.05]
        # Even with the drain deadline already passed, the graph stop used its own
        # finite timeout once, failed, and retained its dependencies (no success).
        rows = _assert_failed_shutdown_retained(root, "retained probe: drain policy")
        assert [row["msg"] for row in rows].count(OVERDUE_WARNING) <= 1
    finally:
        root.shutdown.mark_drained()
        root.finish_graph_hygiene()


# ---------------------------------------------------------------------------
# Startup stop, required-barrier failure, and the final log drain
# ---------------------------------------------------------------------------

def test_sticky_stop_before_startup_never_starts_the_scheduler(
    tmp_xdg: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = RootHarness(tmp_xdg, monkeypatch)  # recording scheduler fake
    root.shutdown = ShutdownRequest()
    root.shutdown.request()
    try:
        root.start()
        assert "scheduler:start" not in root.events
        assert "scheduler:close_admission" in root.events
    finally:
        root.shutdown.mark_drained()
        root.release_leftovers()


def test_failed_required_barrier_holds_lock_and_dependencies_without_teardown(
    root: RootHarness, monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken_proof(_tracker: object, timeout: float | None = None) -> bool:
        raise RuntimeError("plan barrier fault")

    monkeypatch.setattr(execution_plan.PlanWorkTracker, "wait_drained", broken_proof)
    held = threading.Event()

    def hold(started: RootHarness) -> None:
        started.shutdown.request()

    runner = _RootThread(root, hold=hold, scheduler_toml=scheduled_job_toml(None)).start()
    try:
        assert root.shutdown._unconfirmed_reported.wait(_WAIT), "unconfirmed drain never reported"
        held.set()
        _assert_held_state(root)
        assert _messages(root).count(UNCONFIRMED_ERROR) == 1
    finally:
        root.shutdown._unconfirmed_release.set()  # test seam: production never releases
    with pytest.raises(DrainUnconfirmedError):
        runner.join()
    for absent in ("conversation:save", "scratch:remove", "log_store:shutdown"):
        assert absent not in root.events, absent
    assert "Agent stopped." not in _messages(root)


def test_log_sink_drains_last_unbounded_after_root_clients_close(
    root: RootHarness, monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[tuple[object, list[object]]] = []
    shutdown = agent_logging.shutdown_log_store

    def spy(*args: Any, **kwargs: Any) -> None:
        seen.append((kwargs.get("timeout", "default"), [c for c in root.http_clients if not c.is_closed]))
        shutdown(*args, **kwargs)

    monkeypatch.setattr(agent_logging, "shutdown_log_store", spy)
    root.start()
    assert len(seen) == 1
    timeout, open_clients = seen[0]
    assert timeout is None  # the root waits for the sink to finish draining
    assert open_clients == []  # discovery and root embedding clients closed first
    assert root.events[-1] == "log_store:shutdown"


class _SchedulerStartFault(RuntimeError):
    """Injected failure of the scheduler's startup."""


def test_scheduler_start_failure_still_drains_and_tears_down_once(
    tmp_xdg: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = RootHarness(tmp_xdg, monkeypatch)  # recording scheduler fake
    root.shutdown = ShutdownRequest()

    def failing_start(_scheduler: object) -> None:
        root.events.append("scheduler:start:failed")
        # Installed after the harness stubbed logging, so the flush is recorded.
        monkeypatch.setattr(
            agent_logging, "shutdown_log_store",
            lambda **_k: root.events.append("log_store:shutdown"),
        )
        raise _SchedulerStartFault("scheduler could not start")

    saves: list[str] = []
    save = main_mod._save_conversation
    monkeypatch.setattr(
        main_mod, "_save_conversation",
        lambda *a, **k: (saves.append("save"), save(*a, **k))[1],
    )
    try:
        with pytest.raises(_SchedulerStartFault):
            monkeypatch.setattr(main_mod.Scheduler, "start", failing_start)
            root.start()
        events = root.events
        assert "telegram:run" not in events  # startup stopped before serving
        assert root.shutdown.requested is True
        order = [events.index(n) for n in (
            "scheduler:start:failed", "scheduler:close_admission", "scheduler:wait_drained",
        )]
        assert order == sorted(order), events
        assert saves == ["save"]  # the existing teardown path ran once
        assert not list((root.tmp_path / "system-tmp").glob("nsjail-tmp-*"))
        # The SQLite sink still drains once, last, after root clients close.
        assert events.count("log_store:shutdown") == 1
        assert events[-1] == "log_store:shutdown", events
        assert all(c.is_closed for c in root.http_clients)
    finally:
        root.shutdown.mark_drained()
        root.release_leftovers()


def test_scheduler_start_failure_follows_the_graph_cleanup_path(
    tmp_xdg: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = RootHarness(tmp_xdg, monkeypatch, real_graph_writer=True, real_logging=True)
    root.shutdown = ShutdownRequest()

    def failing_start(_scheduler: object) -> None:
        raise _SchedulerStartFault("scheduler could not start")

    try:
        with pytest.raises(_SchedulerStartFault):
            monkeypatch.setattr(main_mod.Scheduler, "start", failing_start)
            root.start(saved_default=INVALID_SAVED, graph_enabled=True)
        events = root.events
        order = [events.index(n) for n in ("graph:writer:stop:returned", "graph:store:close")]
        assert order == sorted(order), events
        assert not root.graph_writer._thread.is_alive()
        # A safe ordinary error still flushes the log sink last, without success.
        assert events.count("log_store:shutdown") == 1
        assert events[-1] == "log_store:shutdown", events
        assert "Agent stopped." not in _messages(root)
    finally:
        root.shutdown.mark_drained()
        root.finish_graph_hygiene()


def test_stop_before_startup_skips_bootstrap_phases_and_still_drains(
    tmp_xdg: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = RootHarness(tmp_xdg, monkeypatch)
    root.shutdown = ShutdownRequest()
    root.shutdown.request()
    phases: list[str] = []
    monkeypatch.setattr(main_mod.ToolIndex, "build", lambda _self: phases.append("index:build"))
    import checkpoint_store
    monkeypatch.setattr(
        checkpoint_store, "startup_checkpoint_notice",
        lambda _store: phases.append("checkpoint:scan"),
    )
    try:
        root.start(graph_enabled=True)
        assert phases == []  # no bootstrap phase after a sticky stop
        assert "graph:store:init" not in root.events
        assert "scheduler:start" not in root.events
        assert "scheduler:wait_drained" in root.events  # the drain still converges
    finally:
        root.shutdown.mark_drained()
        root.release_leftovers()


# ---------------------------------------------------------------------------
# bound-mcp-tool-requests 5.2 — drain/shutdown accounting with a turn handle
# ---------------------------------------------------------------------------

def test_teardown_accounting_unchanged_with_turn_owned_child_and_handle(
    root: RootHarness, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A turn-owned child carrying the turn's MCP handle drains identically."""
    from mcp_client import _ToolRequest
    from mcp_uncertainty import McpUncertainty

    drain_entered = _drain_entered(monkeypatch)
    held: list[SimpleNamespace] = []

    def hold(started: RootHarness) -> None:
        handle = McpUncertainty()
        req = _ToolRequest("mcp_tool", {}, server="srv", owner=handle)
        assert req.try_commit_handoff(lambda: True) is True
        handle.register(req)
        held.append(_submit_cleanup_held_worker(
            started,
            ownership=ExecutionOwnership(
                ORIGIN_ON_DEMAND, owner_turn_id="r-rooturn", mcp_uncertainty=handle,
            ),
        ))
        assert held[0].close_entered.wait(_WAIT), "worker never reached cleanup"
        assert held[0].run_returned.is_set()
        started.shutdown.request()

    runner = _RootThread(root, hold=hold, scheduler_toml=scheduled_job_toml(None)).start()
    try:
        assert drain_entered.wait(_WAIT)
        assert root.builtin._supervisor.active_work_count() == 1
        _assert_held_state(root)
    finally:
        if held:
            held[0].release.set()
    runner.join()
    _assert_single_teardown(root)
