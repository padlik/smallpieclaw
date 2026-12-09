"""Tests for json_mode plan parity: on_tool_trace and working.add_step emitted after plan."""
from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

from tests.execution_harness import ScriptedLLM, RecordingExecutor, run_react

_PLAN_ACTION = json.dumps({
    "action": "plan",
    "plan": {
        "description": "test plan",
        "steps": [{"id": "s1", "tool": "shell", "args": {"command": "echo hi"}}],
        "timeout": 30,
    },
})
_FINISH_ACTION = '{"action": "finish", "result": "done"}'


class TestJsonModePlanParity:
    def test_json_mode_plan_emits_tool_trace(self):
        """Plan action in json_mode emits a tool trace with tool_name == 'plan'."""
        traces = []
        llm = ScriptedLLM([_PLAN_ACTION, _FINISH_ACTION])
        ex = RecordingExecutor()
        with (
            patch("execution_plan.PlanExecutor") as mock_pe,
            patch("execution_plan.PlanStep"),
            patch("execution_plan.ExecutionPlan"),
        ):
            mock_pe.return_value.execute.return_value = {"results": {}, "summary": "ok"}
            run_react(llm, ex, "run a plan", on_tool_trace=traces.append)
        assert any(t.tool_name == "plan" for t in traces)

    def test_json_mode_plan_emits_working_add_step(self):
        """Plan action in json_mode calls working.add_step('plan', ...)."""
        llm = ScriptedLLM([_PLAN_ACTION, _FINISH_ACTION])
        ex = RecordingExecutor()
        working = MagicMock()
        working.has_content.return_value = False
        with (
            patch("execution_plan.PlanExecutor") as mock_pe,
            patch("execution_plan.PlanStep"),
            patch("execution_plan.ExecutionPlan"),
        ):
            mock_pe.return_value.execute.return_value = {"results": {}, "summary": "ok"}
            run_react(llm, ex, "run a plan", working=working)
        plan_calls = [c for c in working.add_step.call_args_list if c.args[0] == "plan"]
        assert plan_calls


class TestUncertainPlanParity:
    """A latched plan still records its feedback message; the model loop stops (6.3)."""

    def test_plan_results_recorded_and_loop_stops_when_latched(self):
        from types import SimpleNamespace
        from unittest.mock import MagicMock

        from mcp_uncertainty import McpUncertainty
        from outcome_utils import (
            MCP_MAY_HAVE_RUN_TEXT,
            is_mcp_uncertain,
            mcp_uncertain_result,
        )
        from react_loop import react_loop
        from tests.execution_harness import build_context

        handle = McpUncertainty()

        class _MessageRefLLM(ScriptedLLM):
            """Keeps a by-reference handle on the loop's message list."""

            def __init__(self, responses):
                super().__init__(responses)
                self.message_list = None

            def chat(self, messages, system=None, progress_cb=None, json_mode=False):
                if json_mode and self.message_list is None:
                    self.message_list = messages
                return super().chat(messages, system, progress_cb, json_mode)

        def factory(*args, **kwargs):
            assert kwargs.get("mcp_uncertainty") is handle
            runner = MagicMock()

            def run(_task):
                handle._latch_from_settlement()  # the step's call settled uncertain
                return mcp_uncertain_result()

            runner.run = run
            runner.close = MagicMock()
            return runner

        builtin = SimpleNamespace(_sub_agent_factory=factory, scheduled=False)
        llm = _MessageRefLLM([_PLAN_ACTION, _FINISH_ACTION])
        ctx = build_context(
            llm, RecordingExecutor(), builtin_executor=builtin, mcp_uncertainty=handle,
        )
        progress: list[str] = []
        with patch("react_loop._build_system_prompt", return_value=("system", None)):
            result = react_loop(ctx, "run a plan", progress_callback=progress.append)

        assert is_mcp_uncertain(result)
        assert result == MCP_MAY_HAVE_RUN_TEXT
        # The plan action was the only model call: no continuation afterwards.
        assert len(llm.calls) == 1
        # The plan results are still recorded as the feedback message.
        feedback = llm.message_list[-1]
        assert feedback["role"] == "user"
        assert feedback["content"].startswith("Plan execution results")
        assert MCP_MAY_HAVE_RUN_TEXT in feedback["content"]
