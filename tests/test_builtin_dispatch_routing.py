"""Routing/dispatch-table invariants for BuiltinExecutor.

Change: split-builtin-executor-modules. These white-box tests guard the
dispatch *framework* against table drift as tool bodies move into the
``builtin_tools`` package across later phases:

  * the frozen 24-tool built-in set,
  * the 23-entry ``_exec_table`` (every tool except ``vision_query``),
  * the confirmation-capable ``_run_table`` (shell/file/graph/secret),
  * the ``vision_query`` seam (declared built-in, no dispatch handler), and
  * total dispatch: an unknown tool name yields an error result, never raises.
"""

from __future__ import annotations

from builtin_executor import BUILTIN_TOOLS, BuiltinExecutor

_FROZEN_TOOLS = frozenset({
    "secret_get",
    "shell",
    "file_read",
    "file_write",
    "file_diff",
    "file_send",
    "schedule",
    "spawn_agent",
    "get_agent_result",
    "wait_for_any_agent",
    "cancel_agent",
    "memory_write",
    "vision_query",
    "file_patch",
    "memory_graph_search",
    "memory_graph_store",
    "log_query",
    "log_detail",
    "shell_env_set",
    "shell_env_unset",
    "shell_env_list",
    "shell_env_get",
    "context_profile",
    "skill_load",
})

_CONFIRMATION_TOOLS = frozenset({
    "shell",
    "file_read",
    "file_write",
    "file_patch",
    "file_diff",
    "file_send",
    "memory_graph_store",
    "secret_get",
    "skill_load",
})


def _executor(make_builtin_executor) -> BuiltinExecutor:
    """Construct an executor with defaults (no external collaborators wired)."""
    return make_builtin_executor()


def test_builtin_set_is_frozen_twenty_four(make_builtin_executor):
    assert len(_FROZEN_TOOLS) == 24
    assert set(BUILTIN_TOOLS) == set(_FROZEN_TOOLS)


def test_exec_table_covers_every_non_vision_tool(make_builtin_executor):
    ex = _executor(make_builtin_executor)
    assert set(ex._exec_table) == set(_FROZEN_TOOLS) - {"vision_query"}
    assert len(ex._exec_table) == 23


def test_run_table_contains_only_confirmation_capable_tools(make_builtin_executor):
    ex = _executor(make_builtin_executor)
    assert set(ex._run_table) == set(_CONFIRMATION_TOOLS)
    assert len(_CONFIRMATION_TOOLS) == 9
    # The two new sub-agent control tools are explicitly not confirmation-gated.
    assert "wait_for_any_agent" not in ex._run_table
    assert "cancel_agent" not in ex._run_table
    # log_detail is read-only and not confirmation-capable.
    assert "log_detail" not in ex._run_table


def test_log_detail_routes_to_handler(make_builtin_executor):
    ex = _executor(make_builtin_executor)
    assert "log_detail" in ex._exec_table
    # Dispatch through execute() so the public _CallContext path is exercised.
    result = ex.execute("log_detail", {"id": 0})
    assert result["success"] is True
    payload = result["output"]
    assert "\"found\": false" in payload or '"found": false' in payload


def test_vision_query_is_declared_but_has_no_dispatch_handler(make_builtin_executor):
    ex = _executor(make_builtin_executor)
    assert ex.is_builtin("vision_query") is True
    assert "vision_query" not in ex._exec_table
    assert "vision_query" not in ex._run_table


def test_unknown_tool_returns_error_result_without_raising(make_builtin_executor):
    ex = _executor(make_builtin_executor)
    result = ex.execute("no_such_tool_xyz", {})
    assert result["success"] is False
    assert result["error"]
