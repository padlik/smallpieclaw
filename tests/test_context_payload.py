"""Unit tests for sub-agent context payload functionality.

Covers:
  - payload truncation in react_loop
  - payload injection into the sub-agent system prompt
  - spawn_agent forwarding + transient nature
  - prompt variant selection for sub-agents vs direct spawn
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest


from memory_store import ShortTermMemory
from sub_agent_supervisor import (
    ExecutionOwnership,
    SubmissionRequest,
    SubAgentSupervisor,
    SupervisionOptions,
)
from react_loop import (
    ReactContext,
    _format_parent_context,
    _truncate_context_payload,
)
from tests.inline_futures import run_inline_future


# ---------------------------------------------------------------------------
# Truncate context payload
# ---------------------------------------------------------------------------

class TestTruncateContextPayload:
    """Tests for ``_truncate_context_payload``."""

    def test_small_payload_unchanged(self):
        payload = {"user_goal": "check disk usage", "memory": "warn at 90%"}
        assert _truncate_context_payload(payload) == payload

    def test_large_payload_truncates_values(self):
        payload = {
            "summary": "x" * 3000,
            "detail": "y" * 3000,
        }
        result = _truncate_context_payload(payload)
        for value in result.values():
            assert len(value) < 2000
            assert value.endswith("...")

    def test_preserves_all_keys(self):
        payload = {
            "summary": "x" * 3000,
            "detail": "y" * 3000,
            "note": "z" * 3000,
        }
        result = _truncate_context_payload(payload)
        assert set(result.keys()) == set(payload.keys())

    def test_empty_payload(self):
        assert _truncate_context_payload({}) == {}


# ---------------------------------------------------------------------------
# Context payload injection into system prompt
# ---------------------------------------------------------------------------

class TestContextPayloadInjection:
    """Tests for ``_format_parent_context`` rendering."""

    def test_depth_zero_returns_empty(self):
        ctx = MagicMock()
        ctx.depth = 0
        ctx._context_payload = {"summary": "should be ignored"}
        assert _format_parent_context(ctx) == ""

    def test_subagent_with_payload_renders_section(self):
        ctx = MagicMock()
        ctx.depth = 1
        ctx._context_payload = {
            "conversation_summary": "User asked about disk space",
            "relevant_memory": ["disk_warning: 90% full"],
        }
        section = _format_parent_context(ctx)
        assert section.startswith("PARENT CONTEXT (injected by parent agent):")
        assert "conversation_summary:" in section
        assert "disk_warning: 90% full" in section

    def test_subagent_without_payload_returns_empty(self):
        ctx = MagicMock()
        ctx.depth = 1
        ctx._context_payload = {}
        assert _format_parent_context(ctx) == ""


# ---------------------------------------------------------------------------
# spawn_agent handling of context_payload
# ---------------------------------------------------------------------------

def _make_runner(agent_id: str = "sa-ctx01") -> MagicMock:
    runner = MagicMock()
    runner.agent_id = agent_id
    runner._model_id = "test-model"
    runner.model_id = "test-model"
    runner._cancel_event = MagicMock()
    runner._llm = MagicMock()
    runner._agent = MagicMock()
    runner._agent.max_iterations = 8
    runner._agent._trace_id = None
    runner.trace_id = None
    runner._short_term = ShortTermMemory(max_turns=50)
    runner.short_term = runner._short_term
    return runner


def _make_registry(count: int = 0) -> MagicMock:
    reg = MagicMock()
    reg.count_managed.return_value = count
    return reg


class TestSpawnAgentContextPayload:
    """Tests for ``spawn_agent`` context_payload argument handling."""

    def test_spawn_agent_accepts_context_payload(self, make_builtin_executor):
        factory = MagicMock(return_value=_make_runner())
        exc = make_builtin_executor(sub_agent_factory=factory)

        with patch("sub_agent_registry.get_registry", return_value=_make_registry(0)), \
             patch.object(exc._supervisor._pool, "submit", return_value=MagicMock()):
            result = exc._exec_spawn_agent(
                {
                    "task": "do work",
                    "context_payload": {
                        "conversation_summary": "User asked about disk space",
                        "relevant_memory": ["disk_warning: 90% full"],
                    },
                },
                caller_depth=0,
            )

        assert result["success"] is True

    def test_context_payload_passed_to_factory(self, make_builtin_executor):
        captured = {}

        def factory(**kwargs):
            captured.update(kwargs)
            return _make_runner()

        exc = make_builtin_executor(sub_agent_factory=factory)
        payload = {"conversation_summary": "User asked about disk space"}

        with patch("sub_agent_registry.get_registry", return_value=_make_registry(0)), \
             patch.object(exc._supervisor._pool, "submit", return_value=MagicMock()):
            exc._exec_spawn_agent(
                {"task": "do work", "context_payload": payload},
                caller_depth=0,
            )

        assert captured.get("context_payload") == payload

    def test_implicit_context_payload_builds_summary(self, make_builtin_executor):
        """When no context_payload is given, build_spawn_context_summary is used."""
        captured = {}

        def factory(**kwargs):
            captured.update(kwargs)
            return _make_runner()

        memory = MagicMock()
        memory.as_prompt_text.return_value = "persistent memory text"
        exc = make_builtin_executor(sub_agent_factory=factory, memory=memory)
        graph_memory = MagicMock()
        graph_memory.format_for_prompt.return_value = "graph context"
        exc._graph_memory = graph_memory  # type: ignore[attr-defined]

        with patch("sub_agent_registry.get_registry", return_value=_make_registry(0)), \
             patch.object(exc._supervisor._pool, "submit", return_value=MagicMock()):
            exc._exec_spawn_agent(
                {"task": "do work"},
                caller_depth=0,
            )

        payload = captured.get("context_payload")
        assert payload is not None
        assert payload.get("parent_goal") == "do work"
        assert "relevant_memory" in payload
        assert "relevant_graph" in payload

    def test_context_payload_excluded_from_persistence(self, make_builtin_executor, tmp_path):
        """context_payload must not be written to the context_key persistence file."""
        factory = MagicMock(return_value=_make_runner())
        exc = make_builtin_executor(sub_agent_factory=factory, data_dir=str(tmp_path))

        with patch("sub_agent_registry.get_registry", return_value=_make_registry(0)), \
             patch.object(exc._supervisor._pool, "submit",
                          side_effect=run_inline_future):
            exc._exec_spawn_agent(
                {
                    "task": "do work",
                    "context_key": "ctx-payload-test",
                    "context_payload": {"secret": "must not persist"},
                },
                caller_depth=0,
                options=SupervisionOptions(notify=False),
            )

        context_file = tmp_path / "job_contexts" / "ctx-payload-test.json"
        assert context_file.exists()
        saved = context_file.read_text(encoding="utf-8")
        assert "must not persist" not in saved
        assert "context_payload" not in saved
        assert "secret" not in saved

    @pytest.mark.parametrize("trigger", ["cron", "once", "run_now"])
    def test_scheduled_trigger_receives_no_automatic_operator_context(
        self, make_builtin_executor, trigger
    ):
        captured = {}

        def factory(**kwargs):
            captured.update(kwargs)
            return _make_runner(f"sa-{trigger}")

        working = MagicMock()
        working.steps = [
            {"action": "tool", "details": {"tool": "shell", "success": True}},
            {"action": "tool", "details": {"tool": "file_read", "success": True}},
        ]
        memory = MagicMock()
        memory.as_prompt_text.return_value = "operator KV memory"
        results = MagicMock()
        results.as_prompt_text.return_value = "operator result recall"
        graph_memory = MagicMock()
        graph_memory.format_for_prompt.return_value = "operator graph memory"
        exc = make_builtin_executor(
            sub_agent_factory=factory,
            working=working,
            memory=memory,
            results=results,
        )
        exc._graph_memory = graph_memory

        with patch("sub_agent_registry.get_registry", return_value=_make_registry(0)), \
             patch.object(exc._supervisor._pool, "submit", return_value=MagicMock()):
            exc._exec_spawn_agent(
                {"task": f"{trigger} job task"},
                options=SupervisionOptions(
                    source="scheduled",
                    job_tag=f"job-{trigger}",
                    notify=False,
                ),
            )

        assert captured["context_payload"] == {}
        memory.as_prompt_text.assert_not_called()
        results.as_prompt_text.assert_not_called()
        graph_memory.format_for_prompt.assert_not_called()

    def test_scheduled_supervisor_boundary_discards_ambient_parent_payload(self, tmp_path):
        captured = {}
        runner = _make_runner("sa-boundary")

        def factory(**kwargs):
            captured.update(kwargs)
            return runner

        supervisor = SubAgentSupervisor(max_subagents=1)
        request = SubmissionRequest(
            task="scheduled task",
            response_format="text",
            label="nightly",
            context_key=None,
            factory=factory,
            factory_kwargs={
                "context_payload": {
                    "parent_goal": "operator goal",
                    "tool_result_1": "operator tool result",
                    "relevant_memory": "operator KV memory",
                    "relevant_results": "operator recall",
                    "relevant_graph": "operator graph memory",
                }
            },
            data_dir=str(tmp_path),
            ownership=ExecutionOwnership("scheduled"),
        )

        try:
            with patch.object(supervisor._pool, "submit", return_value=MagicMock()):
                result = supervisor.submit(
                    request,
                    SupervisionOptions(source="scheduled", notify=False),
                )
        finally:
            supervisor.shutdown(graceful_timeout=0.1)

        assert result["success"] is True
        assert captured["context_payload"] == {}


# ---------------------------------------------------------------------------
# Real scheduled trigger routes (cron, once, run_now) through admission
# ---------------------------------------------------------------------------

_OPERATOR_MARKERS = (
    "operator goal",
    "operator tool result 1",
    "operator tool result 2",
    "operator KV memory",
    "operator result recall",
    "operator graph memory",
)


@pytest.mark.parametrize("trigger", ["cron", "once", "run_now"])
class TestScheduledTriggerContext:
    """Scheduler-fired runs reach the runtime with no operator context."""

    def test_no_parent_context_payload(
        self, trigger, make_builtin_executor, tmp_path, monkeypatch,
    ):
        from tests.test_agent_runtime_characterization import drive_scheduled_trigger

        ctx, _operator = drive_scheduled_trigger(
            trigger, make_builtin_executor, tmp_path, monkeypatch,
        )
        assert ctx._context_payload == {}
        assert _format_parent_context(ctx) == ""

    def test_system_prompt_excludes_operator_context(
        self, trigger, make_builtin_executor, tmp_path, monkeypatch,
    ):
        from react_loop import _assemble_system_prompt
        from tests.test_agent_runtime_characterization import drive_scheduled_trigger

        ctx, _operator = drive_scheduled_trigger(
            trigger, make_builtin_executor, tmp_path, monkeypatch,
        )
        system = _assemble_system_prompt(ctx, "compile the nightly report")
        leaked = [marker for marker in _OPERATOR_MARKERS if marker in system]
        assert leaked == []


# ---------------------------------------------------------------------------
# Prompt variant selection
# ---------------------------------------------------------------------------

class TestPromptVariant:
    """Tests for sub-agent prompt variant wiring."""

    def test_sub_agent_variant_loaded(self, tmp_path):
        """PlanExecutor requests the sub-agent prompt variant when creating runners."""
        from execution_plan import PlanExecutor, PlanStep, ExecutionPlan

        captured = {}

        def factory(**kwargs):
            captured.update(kwargs)
            runner = _make_runner("sa-plan")
            runner.run = MagicMock(return_value='{"success": true, "output": "ok"}')
            return runner

        executor = PlanExecutor(max_concurrent=1, sub_agent_factory=factory)
        ctx = MagicMock(spec=ReactContext)
        ctx.depth = 0
        ctx.trace_id = "r-plan"
        working = MagicMock()
        working.to_summary_text.return_value = "parent summary"
        ctx.working = working

        plan = ExecutionPlan(
            description="test plan",
            steps=[PlanStep(id="step-1", tool="shell", args={"command": "echo hi"})],
        )
        executor.execute(plan, ctx)

        assert captured.get("prompt_variant") == "sub-agent"

    def test_direct_spawn_uses_system_variant(self, make_builtin_executor):
        """A direct spawn_agent call uses system prompts by default."""
        captured = {}

        def factory(**kwargs):
            captured.update(kwargs)
            return _make_runner()

        exc = make_builtin_executor(sub_agent_factory=factory)

        with patch("sub_agent_registry.get_registry", return_value=_make_registry(0)), \
             patch.object(exc._supervisor._pool, "submit", return_value=MagicMock()):
            exc._exec_spawn_agent(
                {"task": "do work"},
                caller_depth=0,
            )

        assert captured.get("prompt_variant") is None


# ---------------------------------------------------------------------------
# Sub-agent prompt variant rendering and ReactContext propagation
# ---------------------------------------------------------------------------

class TestSubAgentVariantRendering:
    """Tests that the sub-agent prompt variant renders without missing variables."""

    def test_sub_agent_variant_renders_task(self):
        """build_system_prompt(mode="sub-agent") renders the delegated task.

        Regression test: the sub-agent ``02-task.md`` template references
        ``{{task}}``; ``build_system_prompt`` must supply it so rendering does
        not raise ``UnresolvedVariableError``.
        """
        import os

        from prompt_loader import build_system_prompt

        prompts_dir = os.path.join(
            os.path.dirname(os.path.dirname(__file__)), "prompts"
        )

        tool_index = MagicMock()
        tool_index.search.return_value = []
        memory = MagicMock()
        memory.as_prompt_text.return_value = "No memory."
        llm = MagicMock()
        llm._models = []
        llm.llm_cfg = {}

        with patch("prompt_builder.format_tools", return_value="No tools."), \
             patch("prompt_builder.format_skills", return_value=""), \
             patch("prompt_builder.format_models", return_value=""), \
             patch("prompt_builder.format_log_section", return_value="Log."), \
             patch("prompt_loader.estimate_tokens", return_value=1):
            prompt, _ = build_system_prompt(
                tool_index=tool_index,
                memory=memory,
                results=None,
                skill_registry=None,
                llm=llm,
                tmp_dir="/tmp/agent",
                downloads_dir="downloads",
                log_file="agent.log",
                log_backup_count=30,
                top_tools=3,
                user_goal="summarise the logs",
                prompts_dir=prompts_dir,
                mode="sub-agent",
            )

        assert "summarise the logs" in prompt
        assert "YOUR TASK:" in prompt


class TestReactContextPropagation:
    """Tests that AgentController.run propagates sub-agent context fields to ctx."""

    def test_run_propagates_context_payload_and_variant(self, make_agent_controller):
        """``_context_payload`` and ``_prompt_variant`` reach the ReactContext.

        Regression test: react_loop reads these off the ReactContext, so
        AgentController.run must copy them from the controller onto ``ctx``.
        """
        captured = {}

        def fake_loop(ctx, *_args, **_kwargs):
            captured["context_payload"] = ctx._context_payload
            captured["prompt_variant"] = ctx._prompt_variant
            return "done"

        llm = MagicMock()
        llm._active_idx = 0
        llm._trace_id = ""

        agent = make_agent_controller(
            llm=llm,
            builtin_executor=MagicMock(),
        )
        agent._context_payload = {"parent_goal": "check disk"}
        agent._prompt_variant = "sub-agent"

        with patch("agent_controller.react_loop", side_effect=fake_loop):
            result = agent.run("do work")

        assert result == "done"
        assert captured["context_payload"] == {"parent_goal": "check disk"}
        assert captured["prompt_variant"] == "sub-agent"


# ---------------------------------------------------------------------------
# Live route template family vs. section mode
# (decouple-prompt-routing-from-creativity)
# ---------------------------------------------------------------------------

from functools import partial  # noqa: E402

from config_schema import AgentConfig  # noqa: E402
from prompt_loader import build_system_prompt as _real_build_system_prompt  # noqa: E402
from tests.test_agent_runtime_characterization import (  # noqa: E402,F401
    make_runner,
    pin_a,
    registry,
)


@pytest.fixture
def child_runner(make_runner):  # noqa: F811 - delegates to imported fixture
    """Real ``SubAgentRunner`` factory on an admitted pin (characterization fixture)."""
    return make_runner

_SYSTEM_MARKER = "You are a home-server management agent."
_CHILD_MARKER = "You are a focused sub-agent"
_ONDEMAND_SENTINEL = "PARENT-SENTINEL-ONDEMAND-7f3a"
_PLAN_SENTINEL = "PARENT-SENTINEL-PLANSTEP-91c2"


def _render_live(ctx, goal: str = "route goal", prompts_dir=None) -> str:
    """Render *ctx* through ``react_loop._assemble_system_prompt``.

    Uses the real Markdown loader (the repository ``prompts/`` tree unless a
    fixture *prompts_dir* is supplied); only dynamic collaborator formatting
    is stubbed.
    """
    from react_loop import _assemble_system_prompt

    builder = (
        _real_build_system_prompt if prompts_dir is None
        else partial(_real_build_system_prompt, prompts_dir=str(prompts_dir))
    )
    with patch("react_loop._build_system_prompt", builder), \
         patch("prompt_builder.format_tools", return_value="No tools."), \
         patch("prompt_builder.format_skills", return_value=""), \
         patch("prompt_builder.format_models", return_value=""), \
         patch("prompt_builder.format_log_section", return_value="Log."):
        return _assemble_system_prompt(ctx, goal, model_catalog_view=None)


def _capture_run_ctx(run):
    """Invoke *run* with the ReAct loop replaced; return the built context."""
    captured: dict = {}

    def _fake_loop(ctx, *_a, **_k):
        captured["ctx"] = ctx
        return "ok"

    with patch("agent_controller.react_loop", side_effect=_fake_loop):
        run()
    return captured["ctx"]


def _main_ctx(make_agent_controller, mode: str):
    ctrl = make_agent_controller(agent_cfg=AgentConfig(creativity_mode=mode))
    return _capture_run_ctx(lambda: ctrl.run("main goal"))


def _main_resume_ctx(make_agent_controller, tmp_path, mode: str):
    from call_attempt_state import CallAttemptState
    from checkpoint_store import CheckpointStore

    store = CheckpointStore(str(tmp_path))
    store.save("r-0a1b2c3d", {
        "format_version": 2,
        "trace_id": "r-0a1b2c3d",
        "user_goal": "main goal",
        "messages": [{"role": "user", "content": "main goal"}],
        "step": 1, "goal_idx": 0, "max_steps": 8, "json_fail_streak": 0,
        "model_id": "canonical-test-id",
        "attempt_state": CallAttemptState().to_dict(),
        "error_info": {"type": "timeout", "message": "t", "retryable": True, "detail": ""},
        "created_at": "2026-12-18T10:00:00Z",
    })
    llm = MagicMock()
    llm._active_idx = 0
    llm.llm_cfg = {"id": "canonical-test-id", "model": "upstream"}
    ctrl = make_agent_controller(
        llm=llm, checkpoint_store=store,
        agent_cfg=AgentConfig(creativity_mode=mode),
    )
    ctx = _capture_run_ctx(lambda: ctrl.run("main goal", resume_from="r-0a1b2c3d"))
    assert ctx.trace_id == "r-0a1b2c3d"
    return ctx


def _child_ctx(child_runner, mode: str, *, payload=None, variant=None, label="on-demand"):
    runner = child_runner(
        agent_cfg=AgentConfig(creativity_mode=mode),
        context_payload=payload,
        prompt_variant=variant,
        label=label,
    )
    return _capture_run_ctx(lambda: runner.run("child task"))


def _mode_fixture(root):
    """Family-marked, mode-specific Markdown sections for filtering checks.

    Like the real templates, only the child family references
    ``{{ parent_context }}``.
    """
    for family in ("system", "sub-agent"):
        d = root / family
        d.mkdir()
        parent_ref = "{{ parent_context }}" if family == "sub-agent" else ""
        (d / "marker.md").write_text(
            f"---\nsection: marker\norder: 1\nmode: all\n---\nFAMILY={family}\n"
            + parent_ref
        )
        for order, mode in enumerate(("sub-agent", "default", "planner"), start=2):
            (d / f"{mode}.md").write_text(
                f"---\nsection: only-{mode}\norder: {order}\nmode: {mode}\n---\n"
                f"SECTION={mode}\n"
            )


class TestLiveRouteFamilyRealMarkdown:
    """Real ``prompts/`` Markdown through the live assembly path."""

    @pytest.mark.parametrize("mode", ["default", "sub-agent"])
    def test_main_uses_system_markdown(self, make_agent_controller, mode):
        prompt = _render_live(_main_ctx(make_agent_controller, mode))
        assert _SYSTEM_MARKER in prompt
        assert _CHILD_MARKER not in prompt

    @pytest.mark.parametrize("mode", ["default", "sub-agent"])
    def test_main_resume_uses_system_markdown(
        self, make_agent_controller, tmp_path, mode,
    ):
        prompt = _render_live(_main_resume_ctx(make_agent_controller, tmp_path, mode))
        assert _SYSTEM_MARKER in prompt
        assert _CHILD_MARKER not in prompt

    @pytest.mark.parametrize("mode", ["default", "sub-agent"])
    def test_on_demand_uses_system_markdown_without_parent_payload(
        self, child_runner, mode,
    ):
        ctx = _child_ctx(
            child_runner, mode, payload={"parent_goal": _ONDEMAND_SENTINEL},
        )
        assert ctx.depth == 1
        prompt = _render_live(ctx)
        assert _SYSTEM_MARKER in prompt
        assert _CHILD_MARKER not in prompt
        assert _ONDEMAND_SENTINEL not in prompt

    @pytest.mark.parametrize("mode", ["default", "sub-agent"])
    def test_diagnostic_uses_system_markdown(self, child_runner, mode):
        # Diagnostic construction passes neither payload nor prompt variant.
        prompt = _render_live(_child_ctx(child_runner, mode, label="diagnose-s1"))
        assert _SYSTEM_MARKER in prompt
        assert _CHILD_MARKER not in prompt

    @pytest.mark.parametrize("mode", ["default", "sub-agent"])
    def test_plan_step_uses_child_markdown_with_parent_summary(self, child_runner, mode):
        ctx = _child_ctx(
            child_runner, mode,
            payload={"parent_working_summary": _PLAN_SENTINEL},
            variant="sub-agent", label="plan-s1",
        )
        prompt = _render_live(ctx)
        assert _CHILD_MARKER in prompt
        assert _SYSTEM_MARKER not in prompt
        assert _PLAN_SENTINEL in prompt
        assert "PARENT CONTEXT (injected by parent agent):" in prompt


@pytest.mark.parametrize("trigger", ["cron", "once", "run_now"])
@pytest.mark.parametrize("mode", ["default", "sub-agent"])
def test_scheduled_route_uses_system_markdown_without_operator_context(
    trigger, mode, make_builtin_executor, tmp_path, monkeypatch,
):
    from tests.test_agent_runtime_characterization import drive_scheduled_trigger

    ctx, _operator = drive_scheduled_trigger(
        trigger, make_builtin_executor, tmp_path, monkeypatch, creativity_mode=mode,
    )
    assert ctx.creativity_mode == mode
    prompt = _render_live(ctx, "compile the nightly report")
    assert _SYSTEM_MARKER in prompt
    assert _CHILD_MARKER not in prompt
    assert [m for m in _OPERATOR_MARKERS if m in prompt] == []
    assert "PARENT CONTEXT" not in prompt


class TestLiveRouteSectionFiltering:
    """Fixture Markdown with mode-specific sections through the live path."""

    def test_main_sub_agent_creativity_filters_system_markdown(
        self, make_agent_controller, tmp_path,
    ):
        _mode_fixture(tmp_path)
        prompt = _render_live(_main_ctx(make_agent_controller, "sub-agent"), prompts_dir=tmp_path)
        assert "FAMILY=system" in prompt
        assert "SECTION=sub-agent" in prompt
        assert "SECTION=default" not in prompt

    def test_main_default_creativity(self, make_agent_controller, tmp_path):
        _mode_fixture(tmp_path)
        prompt = _render_live(_main_ctx(make_agent_controller, "default"), prompts_dir=tmp_path)
        assert "FAMILY=system" in prompt
        assert "SECTION=default" in prompt
        assert "SECTION=sub-agent" not in prompt

    def test_on_demand_sub_agent_creativity(self, child_runner, tmp_path):
        _mode_fixture(tmp_path)
        ctx = _child_ctx(child_runner, "sub-agent", payload={"parent_goal": _ONDEMAND_SENTINEL})
        prompt = _render_live(ctx, prompts_dir=tmp_path)
        assert "FAMILY=system" in prompt
        assert "SECTION=sub-agent" in prompt
        assert _ONDEMAND_SENTINEL not in prompt

    def test_planner_override_filters_system_markdown(self, child_runner, tmp_path):
        _mode_fixture(tmp_path)
        ctx = _child_ctx(child_runner, "default", variant="planner")
        prompt = _render_live(ctx, prompts_dir=tmp_path)
        assert "FAMILY=system" in prompt
        assert "SECTION=planner" in prompt
        assert "SECTION=default" not in prompt

    def test_plan_step_filters_child_markdown_in_sub_agent_mode(self, child_runner, tmp_path):
        _mode_fixture(tmp_path)
        ctx = _child_ctx(
            child_runner, "default",
            payload={"parent_working_summary": _PLAN_SENTINEL}, variant="sub-agent",
        )
        prompt = _render_live(ctx, prompts_dir=tmp_path)
        assert "FAMILY=sub-agent" in prompt
        assert "SECTION=sub-agent" in prompt
        assert "SECTION=default" not in prompt
        assert _PLAN_SENTINEL in prompt

    def test_depth_zero_ignores_variant_override(self, make_agent_controller, tmp_path):
        _mode_fixture(tmp_path)
        ctx = _main_ctx(make_agent_controller, "default")
        ctx._prompt_variant = "sub-agent"
        prompt = _render_live(ctx, prompts_dir=tmp_path)
        assert "FAMILY=system" in prompt
        assert "SECTION=default" in prompt
