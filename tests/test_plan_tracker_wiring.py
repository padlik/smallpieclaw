"""Daemon plan-work tracker wiring (drain-workers-before-teardown 1.5).

A plan step started through the real ``react_loop`` plan path is admitted on
the daemon-owned :class:`PlanWorkTracker` carried by the run context.
"""

from __future__ import annotations

import threading
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import execution_plan
import react_loop
from agent_runtime import AgentRuntime, RuntimeProfile
from execution_plan import PlanWorkTracker
from react_loop import ReactContext
from tests.root_startup_harness import RootHarness
from tests.test_agent_runtime_skeleton import (  # noqa: F401 — shared fixtures used by name
    _runtime,
    build,
    pin_a,
    registry,
)


class _BlockingRunner:
    """Plan-step runner that holds in ``run`` until released."""

    label = "plan-step"
    agent_id = "id-plan-step"

    def __init__(self) -> None:
        self.started = threading.Event()
        self.release = threading.Event()

    def run(self, _task: str, **_kwargs: object) -> str:
        self.started.set()
        assert self.release.wait(10), "test never released the plan step"
        return "ok"

    def cancel(self) -> None:
        """Cooperative cancel is irrelevant here."""

    def close(self) -> None:
        """Nothing to release."""


@pytest.fixture(autouse=True)
def _no_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(execution_plan, "register_run", lambda *_a, **_k: None)
    monkeypatch.setattr(execution_plan, "deregister_run", lambda *_a, **_k: None)


_PLAN = {"description": "one step", "steps": [{"id": "s1", "tool": "shell", "args": {"command": "true"}}]}


def test_plan_step_started_through_react_loop_is_counted_by_daemon_tracker() -> None:
    tracker = PlanWorkTracker()
    runner = _BlockingRunner()
    builtin = SimpleNamespace(_sub_agent_factory=lambda *_a, **_k: runner)
    ctx = ReactContext(
        llm=MagicMock(), tool_index=MagicMock(), memory=MagicMock(),
        builtin_executor=builtin, mcp_manager=None, skill_registry=None,
        cancel_event=threading.Event(), plan_work_tracker=tracker,
    )
    done = threading.Event()
    thread = threading.Thread(
        target=lambda: (react_loop._run_plan(ctx, dict(_PLAN), 8, lambda _m: None), done.set()),
        daemon=True,
    )
    thread.start()
    try:
        assert runner.started.wait(10), "plan step never started"
        assert tracker.active_work_count() == 1
    finally:
        runner.release.set()
        thread.join(10)
    assert done.is_set()
    assert tracker.wait_drained(timeout=10) is True


def test_react_context_built_for_a_controller_carries_its_plan_tracker() -> None:
    tracker = PlanWorkTracker()
    deps = MagicMock()
    controller = SimpleNamespace(
        runtime_deps=deps, _context_payload=None, _prompt_variant=None, plan_work_tracker=tracker,
    )
    from dataclasses import fields

    from agent_runtime import ControllerDeps

    deps_values = {f.name: None for f in fields(ControllerDeps)}
    deps_values.update(llm=MagicMock(), tool_index=MagicMock(), memory=MagicMock())
    controller.runtime_deps = ControllerDeps(**deps_values)

    ctx = AgentRuntime.build_react_context(controller, "r-00000001")

    assert ctx.plan_work_tracker is tracker



@pytest.mark.parametrize("profile", [RuntimeProfile.ON_DEMAND_SUBAGENT, RuntimeProfile.PLAN_STEP_AGENT])
def test_sub_agent_built_by_runtime_carries_the_daemon_plan_tracker(
    build, pin_a, profile,  # noqa: F811 — pytest fixtures imported above
) -> None:
    tracker = PlanWorkTracker()
    runtime = _runtime(plan_work_tracker=tracker)

    runner = build(runtime, profile, run_model=pin_a)

    ctx = AgentRuntime.build_react_context(runner._agent, "r-00000002")
    assert ctx.plan_work_tracker is tracker



def test_root_wires_one_daemon_tracker_into_main_and_sub_agent_contexts(tmp_xdg, monkeypatch) -> None:
    root = RootHarness(tmp_xdg, monkeypatch)
    try:
        root.start()
        tracker = root.main_controller.plan_work_tracker
        assert isinstance(tracker, PlanWorkTracker)
        assert root.runtime._plan_work_tracker is tracker
    finally:
        root.release_leftovers()
