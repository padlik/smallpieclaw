"""Startup-unavailable shell is not offered (require-isolated-shell task 1.3).

Native tool definitions and textual tool discovery omit ``shell`` when the
executor's startup readiness is false, keep every unrelated tool, and keep
``shell`` registered so direct or stale calls reach the structured refusal.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import react_loop
from builtin_executor import ScheduledToolDispatch
from builtin_tools.schemas import (
    BUILTIN_TOOL_SCHEMAS,
    PSEUDO_TOOL_SCHEMAS,
    build_tool_definitions,
    unavailable_builtin_names,
    without_hidden_builtins,
)
from outcome_utils import read_execution
from tests.execution_harness import RecordingExecutor, ScriptedLLM, build_context
from tests.test_profile_admission_matrix import make_world  # noqa: F401 - reused fixture
from tool_index import ToolIndex
from tool_registry import ToolRegistry


def _names(defs: list[dict]) -> list[str]:
    return [d["function"]["name"] for d in defs]


@pytest.fixture
def unready(make_builtin_executor):
    ex = make_builtin_executor()  # no PathPolicy: shell never startup-ready
    assert ex.shell_startup_ready is False
    return ex


@pytest.fixture
def ready(jailed_executor):
    return jailed_executor()


# ---------------------------------------------------------------------------
# Readiness → hidden names
# ---------------------------------------------------------------------------


_SHELL_FAMILY = frozenset({
    "shell", "shell_env_set", "shell_env_unset", "shell_env_list", "shell_env_get",
})


class TestUnavailableBuiltinNames:
    def test_unready_hides_shell_and_shell_env_tools(self, unready):
        assert unavailable_builtin_names(unready) == _SHELL_FAMILY

    def test_ready_hides_nothing(self, ready):
        assert unavailable_builtin_names(ready) == frozenset()

    def test_scheduled_view_reads_through(self, unready):
        assert unavailable_builtin_names(ScheduledToolDispatch(unready)) == _SHELL_FAMILY

    @pytest.mark.parametrize("executor", [None, object(), MagicMock()],
                             ids=["none", "no-attribute", "mock"])
    def test_executor_without_explicit_false_hides_nothing(self, executor):
        assert unavailable_builtin_names(executor) == frozenset()


# ---------------------------------------------------------------------------
# Native offers
# ---------------------------------------------------------------------------


class _McpTool(SimpleNamespace):
    pass


def _mcp(*names: str):
    return SimpleNamespace(get_tools=lambda: [
        _McpTool(name=n, description=f"mcp {n}", input_schema=None) for n in names
    ])


class TestNativeDefinitions:
    def test_default_offers_shell(self):
        assert "shell" in _names(build_tool_definitions())

    def test_nothing_hidden_returns_definitions_unchanged(self):
        defs = build_tool_definitions()
        assert without_hidden_builtins(defs, frozenset()) == defs

    def test_hidden_shell_omitted_and_others_kept(self):
        names = _names(without_hidden_builtins(build_tool_definitions(), frozenset({"shell"})))
        assert "shell" not in names
        expected = (set(BUILTIN_TOOL_SCHEMAS) | set(PSEUDO_TOOL_SCHEMAS)) - {"shell"}
        assert set(names) == expected

    def test_mcp_tool_cannot_shadow_hidden_shell(self):
        defs = without_hidden_builtins(
            build_tool_definitions(_mcp("shell", "mcp_other")), frozenset({"shell"}),
        )
        names = _names(defs)
        assert "shell" not in names
        assert "mcp_other" in names

    def test_mcp_semantics_unchanged_when_shell_available(self):
        names = _names(build_tool_definitions(_mcp("shell", "mcp_other")))
        assert names.count("shell") == 1
        assert "mcp_other" in names


class TestReactLoopOffers:
    def _defs(self, executor) -> list[str]:
        ctx = build_context(ScriptedLLM(['{"action": "finish", "summary": "x"}']), RecordingExecutor())
        ctx.builtin_executor = executor
        ctx._tool_defs = None
        react_loop._ensure_tool_defs(ctx)
        return _names(ctx._tool_defs)

    def test_unready_executor_not_offered_shell(self, unready):
        names = self._defs(unready)
        assert not _SHELL_FAMILY & set(names)
        assert "file_read" in names and "spawn_agent" in names

    def test_ready_executor_offered_shell_env_tools(self, ready):
        assert _SHELL_FAMILY <= set(self._defs(ready))

    def test_scheduled_view_not_offered_shell(self, unready):
        assert "shell" not in self._defs(ScheduledToolDispatch(unready))

    def test_ready_executor_offered_shell(self, ready):
        assert "shell" in self._defs(ready)


# ---------------------------------------------------------------------------
# Textual discovery
# ---------------------------------------------------------------------------


def _index(tmp_path, executor, vectors: dict[str, list[float]] | None = None) -> ToolIndex:
    llm = MagicMock()
    llm.embed.return_value = [1.0, 0.0]
    index = ToolIndex(ToolRegistry(), llm, str(tmp_path / "idx.json"), builtin_executor=executor)
    if vectors is not None:
        index._index = {n: {"description": "d", "vector": v} for n, v in vectors.items()}
    return index


class TestTextualDiscovery:
    def test_unready_builtin_list_excludes_shell(self, tmp_path, unready):
        names = [t.name for t in _index(tmp_path, unready)._builtin_tools()]
        assert not _SHELL_FAMILY & set(names)
        assert "file_read" in names

    def test_stale_cached_shell_vector_not_returned(self, tmp_path, unready):
        index = _index(tmp_path, unready, {"shell": [1.0, 0.0], "file_read": [0.9, 0.1]})
        assert [t.name for t in index.search("run a command", top_k=5)] == ["file_read"]

    def test_build_drops_stale_shell_entry(self, tmp_path, unready):
        index = _index(tmp_path, unready, {"shell": [1.0, 0.0]})
        index.build()
        assert "shell" not in index._index

    def test_ready_shell_discoverable(self, tmp_path, ready):
        index = _index(tmp_path, ready, {"shell": [1.0, 0.0], "file_read": [0.0, 1.0]})
        assert index.search("run a command", top_k=1)[0].name == "shell"


class TestRegistrationAndRefusalKept:
    def test_shell_env_tools_registered_and_direct_api_harmless(self, unready):
        for name in _SHELL_FAMILY - {"shell"}:
            assert unready.is_builtin(name)
        assert unready.execute("shell_env_set", {"key": "K", "value": "v"})["success"] is True
        assert unready.execute("shell_env_get", {"key": "K"})["success"] is True
        assert unready.execute("shell_env_list", {})["success"] is True
        assert unready.execute("shell_env_unset", {"key": "K"})["success"] is True

    def test_shell_still_registered_and_refused_with_restart(self, unready):
        assert unready.is_builtin("shell")
        assert "shell" in [t.name for t in unready.all_tools()]
        result = unready.execute("shell", {"command": "echo hi"})
        assert result["error_type"] == "shell_unavailable"
        assert "restart" in result["suggestion"].lower()
        assert read_execution(result) == "refused"


class TestPromptCapabilityWording:
    """Built-in capability prompts must not describe a host-run shell."""

    @pytest.mark.parametrize(
        "path", ["prompts/system/03-capabilities.md", "prompts/sub-agent/03-tools.md"],
    )
    def test_shell_described_as_nsjail_only(self, path):
        from pathlib import Path

        text = (Path(__file__).resolve().parent.parent / path).read_text(encoding="utf-8")
        shell_line = next(line for line in text.splitlines() if line.strip().startswith("shell "))
        assert "host system" not in text
        assert "(if active)" not in text
        assert "nsjail" in shell_line and "only when" in shell_line
        env_lines = [line for line in text.splitlines() if line.strip().startswith("shell_env_")]
        assert len(env_lines) == 4
        for line in env_lines:
            assert "only when shell is available" in line, line

    def test_prompt_fallback_and_tool_descriptions_not_host_execution(self):
        import inspect

        import prompt_builder
        from builtin_tools.descriptors import BUILTIN_TOOLS

        source = inspect.getsource(prompt_builder)
        assert "on the host system" not in source
        shell_schema = BUILTIN_TOOL_SCHEMAS["shell"]["description"]
        for text in (shell_schema, BUILTIN_TOOLS["shell"].description):
            assert "host system" not in text
            assert "nsjail" in text


class TestPlanStepThroughUnavailableExecutor:
    """A real PlanExecutor step dispatching ``shell`` to a startup-unavailable executor."""

    def test_plan_step_shell_refused_without_launch(self, request, monkeypatch):
        import json

        import httpx

        from execution_plan import ExecutionPlan, PlanExecutor, PlanStep
        from tests.test_profile_admission_matrix import RESULT

        launches: list = []

        def _no_launch(*args, **kwargs):
            launches.append(args)
            raise AssertionError("nsjail launcher must not be reached")

        monkeypatch.setattr("builtin_tools.shell.subprocess.Popen", _no_launch)
        world = request.getfixturevalue("make_world")(select=True)
        assert world.executor.shell_startup_ready is False
        replies = iter([
            {"action": "tool", "tool": "shell", "args": {"command": "echo plan-step"}},
            {"action": "finish", "result": RESULT},
        ])

        def chat(request: httpx.Request) -> httpx.Response:
            world.chat_requests.append(request)
            return httpx.Response(200, json={
                "choices": [{"message": {"content": json.dumps(next(replies))}}],
                "usage": {"prompt_tokens": 3, "completion_tokens": 2},
            })

        world._chat = chat
        plan = ExecutionPlan(
            description="shell plan",
            steps=[PlanStep(id="s1", tool="shell", args={"command": "echo plan-step"})],
        )
        result = PlanExecutor(max_concurrent=1).execute(plan, world.parent_ctx())

        assert launches == []
        assert read_execution(result) == "refused", result
        offered = json.loads(world.chat_requests[0].content).get("tools", [])
        assert "shell" not in [t["function"]["name"] for t in offered]
