"""Task 9.7: per-site D8 tests for handled react-loop failures (synthetic data only)."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

from structlog.testing import capture_logs

import react_loop
from react_loop import ReactContext

_PRIVATE = "synthetic-private-canary"


def _ctx(**kw) -> ReactContext:
    return ReactContext(
        llm=MagicMock(), tool_index=MagicMock(), memory=MagicMock(),
        builtin_executor=None, mcp_manager=None, skill_registry=None, **kw,
    )


def _one(logs: list[dict], event: str) -> dict:
    matches = [r for r in logs if r.get("event") == event]
    assert len(matches) == 1, [r.get("event") for r in logs]
    return matches[0]


def _class_only(record: dict, error_type: str) -> None:
    assert record["error_type"] == error_type
    assert "err" not in record and _PRIVATE not in repr(record)


def test_parent_context_format_failure() -> None:
    ctx = _ctx(depth=1)
    ctx._context_payload = {"k": "v"}
    with patch.object(react_loop, "_truncate_context_payload", side_effect=RuntimeError(_PRIVATE)):
        with capture_logs() as logs:
            assert react_loop._format_parent_context(ctx) == ""
    record = _one(logs, "Parent context could not be formatted")
    assert record["log_level"] == "debug"
    _class_only(record, "RuntimeError")


def test_ownerless_grouping_failure_is_class_only() -> None:
    ctx = _ctx()
    ctx._tool_defs = [{"name": "x"}]
    with patch.object(react_loop, "group_tool_defs_by_server", side_effect=RuntimeError(_PRIVATE)):
        with capture_logs() as logs:
            assert "unknown" in react_loop._ownerless_tool_defs_by_server(ctx, set())
    _class_only(_one(logs, "Ownerless tool-definition grouping failed; counting all as unknown"), "RuntimeError")


def test_ownership_grouping_failure_is_class_only() -> None:
    ctx = _ctx()
    ctx._tool_defs = []
    calls: list[int] = []

    def group(*_a, **_k):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError(_PRIVATE)
        return {"builtin": 0}

    with patch.object(react_loop, "group_tool_defs_by_server", side_effect=group):
        with capture_logs() as logs:
            react_loop._tool_defs_by_server_for_context(ctx)
    _class_only(
        _one(logs, "Tool-definition ownership grouping failed; counting without ownership lookup"),
        "RuntimeError",
    )


def test_build_tool_definitions_failure_is_class_only() -> None:
    ctx = _ctx()
    calls: list[int] = []

    def build(**kw):
        calls.append(1)
        if kw.get("mcp_manager") is not None:
            raise RuntimeError(_PRIVATE)
        return []

    ctx.mcp_manager = MagicMock()
    with patch.object(react_loop, "build_tool_definitions", side_effect=build):
        with capture_logs() as logs:
            react_loop._ensure_tool_defs(ctx)
    _class_only(_one(logs, "build_tool_definitions failed; MCP tools skipped"), "RuntimeError")


def test_shorthand_args_parse_failure_records_error_type() -> None:
    with capture_logs() as logs:
        react_loop._normalize_shorthand_action({"action": "shell", "args": "not json"})
    record = _one(logs, "Shorthand action args is not JSON; wrapping in _raw")
    assert (record["action"], record["error_type"]) == ("shell", "JSONDecodeError")


def test_graph_memory_context_failure_records_error_type() -> None:
    ctx = _ctx()
    ctx.graph_memory = MagicMock()
    ctx.graph_memory.format_for_prompt.side_effect = RuntimeError("synthetic graph")
    with capture_logs() as logs:
        react_loop._assemble_system_prompt(ctx, "goal")
    record = _one(logs, "Graph memory context failed")
    assert (record["log_level"], record["error_type"], record["err"]) == (
        "debug", "RuntimeError", "synthetic graph"
    )


# --- loop-level sites (deterministic harness) ---------------------------------

import json  # noqa: E402
import threading  # noqa: E402

from tests.execution_harness import (  # noqa: E402
    RecordingExecutor,
    ScriptedLLM,
    build_context,
    run_react,
)

_FINISH = '{"action":"finish","result":"ok"}'
_SHELL = json.dumps({"action": "shell", "args": {"command": "echo hi"}})


def _run(llm, **overrides) -> list[dict]:
    with capture_logs() as logs:
        run_react(llm, RecordingExecutor(), "synthetic goal", **overrides)
    return logs


def test_on_step_callback_failure() -> None:
    logs = _run(ScriptedLLM([_FINISH]), on_step=MagicMock(side_effect=RuntimeError("synthetic step")))
    record = _one(logs, "on_step callback failed")
    assert (record["log_level"], record["error_type"], record["step"]) == ("debug", "RuntimeError", 1)


def test_step_grouping_failure_is_class_only() -> None:
    with patch.object(react_loop, "_tool_defs_by_server_for_context", side_effect=RuntimeError(_PRIVATE)):
        logs = _run(ScriptedLLM([_FINISH]))
    _class_only(
        _one(logs, "Tool-definition grouping failed; counting without ownership lookup"), "RuntimeError"
    )


def test_request_preparation_failure_is_class_only() -> None:
    from llm_client import LLMError

    with patch.object(react_loop, "_prepare_request", side_effect=LLMError(_PRIVATE)):
        logs = _run(ScriptedLLM([_FINISH]))
    record = _one(logs, "Request preparation failed")
    _class_only(record, "LLMError")
    assert record["step"] == 1 and record["category"]


def test_snapshot_publication_failures_on_final_and_continuing_steps() -> None:
    with patch.object(react_loop, "_publish_context_snapshot", side_effect=RuntimeError("synthetic snap")):
        logs = _run(ScriptedLLM([_SHELL, _FINISH]))
    records = [r for r in logs if r.get("event") == "Context snapshot publication failed"]
    assert sorted(r["step"] for r in records) == [1, 2]
    assert all(r["error_type"] == "RuntimeError" for r in records)


def test_graph_memory_enqueue_failure() -> None:
    writer = MagicMock()
    writer.enqueue.side_effect = RuntimeError("synthetic enqueue")
    logs = _run(ScriptedLLM([_FINISH]), graph_memory_writer=writer)
    record = _one(logs, "Graph memory enqueue failed")
    assert (record["log_level"], record["error_type"]) == ("debug", "RuntimeError")


def test_milestone_notification_failure() -> None:
    logs = _run(
        ScriptedLLM([_SHELL, _FINISH]),
        step_notify_interval=1,
        milestone_notify_fn=MagicMock(side_effect=RuntimeError("synthetic milestone")),
    )
    record = _one(logs, "Milestone notification failed")
    assert (record["error_type"], record["step"]) == ("RuntimeError", 1)


def test_cancelled_run_checkpoint_cleanup_failure() -> None:
    store = MagicMock(spec=["delete", "save"])  # legacy store: no owner handshake
    store.delete.side_effect = OSError("synthetic delete")
    holder: dict = {}

    def on_step(_step: int) -> None:
        holder["ctx"].cancel_event.set()

    llm = ScriptedLLM([_FINISH])
    ctx = build_context(llm, RecordingExecutor(), on_step=on_step)
    holder["ctx"] = ctx
    ctx.checkpoint_store = store
    ctx.checkpoint_enabled = True
    with patch("react_loop._build_system_prompt", return_value=("sys", None)):
        with capture_logs() as logs:
            react_loop.react_loop(ctx, "synthetic goal", progress_callback=lambda _m: None)
    record = _one(logs, "Cancelled-run checkpoint cleanup was blocked; preserving recovery data")
    assert (record["error_type"], record["err"]) == ("OSError", "synthetic delete")


def test_turn_drain_failures() -> None:
    llm = ScriptedLLM([_FINISH])
    ctx = build_context(llm, RecordingExecutor())
    supervisor = MagicMock()
    supervisor.draining_children.return_value = [("sa-1", "running")]
    supervisor.drain_owned_children.side_effect = RuntimeError("synthetic drain")
    supervisor.unaccounted_children.return_value = []
    ctx.builtin_executor._supervisor = supervisor

    def progress(msg: str) -> None:
        if msg.startswith(("__DRAINING__", "__DRAIN_ERROR__")):
            raise RuntimeError("synthetic progress")

    with patch("react_loop._build_system_prompt", return_value=("sys", None)):
        with capture_logs() as logs:
            react_loop.react_loop(ctx, "synthetic goal", progress_callback=progress)
    assert _one(logs, "Draining progress publication failed")["error_type"] == "RuntimeError"
    drain = _one(logs, "Turn drain failed")
    assert (drain["log_level"], drain["error_type"], drain["err"]) == ("error", "RuntimeError", "synthetic drain")
    cleanup = _one(logs, "Sub-agent lifecycle cleanup failed")
    assert (cleanup["error_type"], cleanup["err"]) == ("drain_error", "turn drain failed: synthetic drain")
    assert _one(logs, "Drain error progress publication failed")["error_type"] == "RuntimeError"


def test_final_snapshot_publication_failure() -> None:
    monitor = MagicMock()
    monitor.read.side_effect = RuntimeError("synthetic monitor")
    logs = _run(ScriptedLLM([_FINISH]), context_monitor=monitor)
    assert _one(logs, "Final context snapshot publication failed")["error_type"] == "RuntimeError"


def test_plan_execution_failure() -> None:
    import execution_plan

    ctx = _ctx()
    ctx._sub_agent_factory = MagicMock()
    plan = {"description": "p", "steps": [{"id": "a", "tool": "shell", "args": {}}]}
    with patch.object(execution_plan.PlanExecutor, "execute", side_effect=RuntimeError("synthetic plan")):
        with capture_logs() as logs:
            msg, _steps, ok = react_loop._run_plan(ctx, plan, 10, lambda _m: None)
    assert ok is False and msg.startswith("Plan execution failed")
    record = _one(logs, "Plan execution failed")
    assert (record["log_level"], record["error_type"], record["err"]) == ("error", "RuntimeError", "synthetic plan")


def test_strategy_extraction_start_failure() -> None:
    ctx = _ctx()
    ctx.strategy_memory = MagicMock()
    with patch.object(threading, "Thread", side_effect=RuntimeError("synthetic thread")):
        with capture_logs() as logs:
            react_loop._finish_run(ctx, {"action": "finish", "result": "ok"}, "goal")
    record = _one(logs, "Strategy extraction start failed")
    assert (record["log_level"], record["error_type"]) == ("debug", "RuntimeError")


def test_recovery_checkpoint_write_failure() -> None:
    from react_loop import LLMErrorInfo, _LoopState

    ctx = _ctx(trace_id="r-00000001")
    ctx.checkpoint_store = MagicMock()
    ctx.checkpoint_store.save.side_effect = OSError("synthetic checkpoint")
    ctx.checkpoint_enabled = True
    ctx.llm.llm_cfg = {"id": "m"}
    state = _LoopState(messages=[], goal_idx=0, max_steps=5)
    info = LLMErrorInfo("network", "x", True, "ConnectError")
    with capture_logs() as logs:
        assert react_loop._save_recovery_checkpoint(ctx, state, info, "goal") is False
    record = _one(logs, "Recovery checkpoint could not be written")
    assert (record["error_type"], record["err"]) == ("OSError", "synthetic checkpoint")
