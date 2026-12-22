"""Phase-1 bookkeeping of a deferred ``skill_load`` in the ReAct loop (group 2).

Dispatching a known ID sinks one placeholder result through the normal sink
(so native pairing exists), records one ``_PendingLoad`` in dispatch order and
leaves the outcome bookkeeping (tool count, trace, doom-loop) for phase 2.
"""

from __future__ import annotations

import threading
from unittest.mock import MagicMock, patch

import pytest

import react_loop
from context_manager import validate_native_history
from interfaces import ToolCall
from react_loop import ReactContext, _LoopState, _dispatch_action, _result_sink
from skill_registry import SkillRegistry


@pytest.fixture
def executor(make_builtin_executor, tmp_path):
    skills = tmp_path / "skills"
    for name in ("deploy", "review"):
        (skills / name).mkdir(parents=True)
        (skills / name / "SKILL.md").write_text(f"---\nname: {name}\ndescription: d\n---\nbody\n")
    ex = make_builtin_executor(path_policy=MagicMock(name="path_policy"))
    ex.skill_registry = SkillRegistry(str(skills))
    return ex


def _ctx(executor) -> ReactContext:
    return ReactContext(
        llm=MagicMock(), tool_index=MagicMock(), memory=MagicMock(),
        builtin_executor=executor, mcp_manager=None, skill_registry=executor.skill_registry,
        cancel_event=threading.Event(), working=None,
    )


def _goal_state() -> _LoopState:
    return _LoopState(messages=[{"role": "user", "content": "goal"}], goal_idx=0, max_steps=8)


def _action(skill_id: str) -> dict:
    return {"action": "tool", "tool": "skill_load", "args": {"id": skill_id}}


def _dispatch_native(ctx, state, skill_id: str, call_id: str):
    tc = ToolCall(id=call_id, name="skill_load", arguments={"id": skill_id})
    return _dispatch_action(ctx, _action(skill_id), _result_sink(state, tc), state, "goal", 0.0, lambda _m: None)


def _dispatch_json(ctx, state, skill_id: str):
    state.messages.append({"role": "assistant", "content": '{"action": "tool"}'})
    return _dispatch_action(ctx, _action(skill_id), _result_sink(state), state, "goal", 0.0, lambda _m: None)


def test_native_dispatch_writes_one_valid_call_result_pair(executor):
    state = _goal_state()
    _dispatch_native(_ctx(executor), state, "deploy", "c1")
    assert [m["role"] for m in state.messages] == ["user", "assistant", "tool"]
    assert state.messages[2]["tool_call_id"] == "c1"
    validate_native_history(state.messages)


def test_json_dispatch_writes_one_plain_user_result(executor):
    state = _goal_state()
    _dispatch_json(_ctx(executor), state, "deploy")
    assert [m["role"] for m in state.messages] == ["user", "assistant", "user"]
    assert isinstance(state.messages[-1]["content"], str)


def test_dispatch_records_one_pending_load_tied_to_the_result_message(executor):
    state = _goal_state()
    _dispatch_native(_ctx(executor), state, "deploy", "c1")
    [pending] = state.pending_skill_loads
    assert pending.skill_id == "deploy"
    assert pending.call_id == "c1"
    assert pending.result_ref is state.messages[-1]


def test_json_dispatch_generates_a_skill_call_id(executor):
    state = _goal_state()
    _dispatch_json(_ctx(executor), state, "deploy")
    [pending] = state.pending_skill_loads
    assert pending.call_id.startswith("sk_")
    assert pending.result_ref is state.messages[-1]


def test_pending_load_carries_the_dispatch_log_context(executor):
    state = _goal_state()
    _dispatch_native(_ctx(executor), state, "deploy", "c1")
    [pending] = state.pending_skill_loads
    assert pending.log_context.get("call_id")
    assert isinstance(pending.t0, float)


def test_pending_loads_are_recorded_in_dispatch_order(executor):
    ctx, state = _ctx(executor), _goal_state()
    _dispatch_native(ctx, state, "review", "c1")
    _dispatch_native(ctx, state, "deploy", "c2")
    assert [p.skill_id for p in state.pending_skill_loads] == ["review", "deploy"]


def test_dispatch_accepts_the_action(executor):
    state = _goal_state()
    result = _dispatch_native(_ctx(executor), state, "deploy", "c1")
    assert result is None
    assert state.action_accepted is True


def test_dispatch_skips_the_tool_count(executor):
    state = _goal_state()
    _dispatch_native(_ctx(executor), state, "deploy", "c1")
    assert (state.tool_calls, state.tool_failures) == (0, 0)


def test_dispatch_skips_the_tool_trace(executor):
    state = _goal_state()
    with patch.object(react_loop, "_emit_tool_trace") as trace:
        _dispatch_native(_ctx(executor), state, "deploy", "c1")
    trace.assert_not_called()


def test_dispatch_leaves_the_doom_loop_streak_untouched(executor):
    state = _goal_state()
    state._last_tool_fail_key, state._tool_fail_repeat = "file_read:boom", 2
    _dispatch_native(_ctx(executor), state, "deploy", "c1")
    assert (state._last_tool_fail_key, state._tool_fail_repeat) == ("file_read:boom", 2)


def test_placeholder_carries_no_deferral_internals(executor):
    state = _goal_state()
    _dispatch_native(_ctx(executor), state, "deploy", "c1")
    content = state.messages[-1]["content"]
    for leaked in ("skill_load_log_context", "skill_load_t0", "_execution_disposition", "call_id"):
        assert leaked not in content


def test_unknown_id_is_sunk_as_an_ordinary_refusal(executor):
    state = _goal_state()
    _dispatch_native(_ctx(executor), state, "Deploy", "c1")
    assert state.pending_skill_loads == []
    assert state.tool_calls == 1
    assert "Unknown skill id `Deploy`" in state.messages[-1]["content"]


def test_checkpoint_never_serializes_skill_state(executor):
    state = _goal_state()
    _dispatch_native(_ctx(executor), state, "deploy", "c1")
    store = MagicMock()
    store.save.return_value = True
    ctx = _ctx(executor)
    ctx.checkpoint_store, ctx.checkpoint_enabled, ctx.checkpoint_owner = store, True, None
    ctx.llm = MagicMock(llm_cfg={"id": "m"})
    info = react_loop.LLMErrorInfo("timeout", "t", True, "d")
    react_loop._save_recovery_checkpoint(ctx, state, info, "goal")
    checkpoint = store.save.call_args.args[1]
    assert "pending_skill_loads" not in checkpoint
    assert "skill_activations" not in checkpoint
