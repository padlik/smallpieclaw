"""Defensive ownership of pending ``skill_load`` entries on unexpected failures.

Stages A and C keep ownership of in-flight and remaining loads when a
collaborator raises, so the run-exit finalizer still replaces every unwritten
placeholder and closes each dispatch span exactly once. Finalization failures
never mask the original exception nor skip checkpoint cleanup or the depth-0
child drain.
"""

from __future__ import annotations

import os
from unittest.mock import patch

import pytest
import structlog

import agent_logging
import react_loop
from confirmation import ConfirmationManager
from interfaces import ToolCall
from react_loop import _LoopState, _dispatch_action, _result_sink
from skill_registry import SkillRegistry
from tests.execution_harness import RecordingExecutor, ScriptedLLM, build_context
from tests.test_file_tools_zone import _make_policy

PLACEHOLDER = react_loop._SKILL_LOAD_PLACEHOLDER
NOT_COMPLETED = react_loop._SKILL_LOAD_NOT_COMPLETED_TEXT
CANCELLED = react_loop._SKILL_LOAD_CANCELLED_TEXT
_FINISH = '{"action": "finish", "result": "done"}'
_CLOSE = (agent_logging.LogEvent.TOOL_END, agent_logging.LogEvent.TOOL_FAILED)


class _Operator:
    def request_confirmation(self, *_a) -> bool:
        return True


@pytest.fixture
def ex(make_builtin_executor, tmp_path):
    policy = _make_policy(str(tmp_path))
    executor = make_builtin_executor(path_policy=policy)
    executor._coordinator = ConfirmationManager()
    for name in ("deploy", "review"):
        os.makedirs(os.path.join(policy.skills_dir, name))
        with open(os.path.join(policy.skills_dir, name, "SKILL.md"), "w") as f:
            f.write(f"---\nname: {name}\ndescription: d\n---\n{name} body\n")
    executor.skill_registry = SkillRegistry(policy.skills_dir)
    return executor


@pytest.fixture
def closes():
    """Count skill_load closing records per dispatch call_id."""
    seen: dict[str, int] = {}
    real = agent_logging.log_event

    def spy(event, *args, **kwargs):
        if kwargs.get("tool") == "skill_load" and event in _CLOSE:
            cid = structlog.contextvars.get_contextvars().get("call_id")
            seen[cid] = seen.get(cid, 0) + 1
        return real(event, *args, **kwargs)

    with patch.object(agent_logging, "log_event", spy):
        yield seen


def _ctx(ex, **kw):
    return build_context(ScriptedLLM([_FINISH]), RecordingExecutor(), builtin_executor=ex,
                         confirmation=_Operator(), **kw)


def _state():
    return _LoopState(messages=[{"role": "user", "content": "goal"}], goal_idx=0, max_steps=8)


def _dispatch(ctx, state, skill_id, call_id):
    tc = ToolCall(id=call_id, name="skill_load", arguments={"id": skill_id})
    action = {"action": "tool", "tool": "skill_load", "args": {"id": skill_id}}
    _dispatch_action(ctx, action, _result_sink(state, tc), state, "goal", 0.0, lambda _m: None)
    return state.messages[-1]


def _run(ctx, state):
    with patch("react_loop._build_system_prompt", return_value=("sys", None)):
        return react_loop.react_loop(ctx, "goal", progress_callback=lambda _m: None, initial_state=state)


def _starts(state) -> int:
    return len(state.pending_skill_loads)


# ---------------------------------------------------------------------------
# Finding 1: stages keep ownership on exceptions
# ---------------------------------------------------------------------------

def test_stage_a_exception_finalizes_in_flight_and_later_entries(ex, closes):
    ctx, state = _ctx(ex), _state()
    first = _dispatch(ctx, state, "review", "c1")
    second = _dispatch(ctx, state, "deploy", "c2")
    with patch.object(ex, "resolve_skill_load", side_effect=RuntimeError("boom")):
        with pytest.raises(RuntimeError, match="boom"):
            _run(ctx, state)
    assert first["content"] == NOT_COMPLETED and second["content"] == NOT_COMPLETED
    assert state.pending_skill_loads == []
    assert sorted(closes.values()) == [1, 1] and len(closes) == 2


def test_stage_a_exception_keeps_earlier_short_candidates_owned(ex, closes):
    ctx, state = _ctx(ex), _state()
    _dispatch(ctx, state, "deploy", "c1")
    react_loop._resolve_skill_loads_pre(ctx, state, lambda _m: None)
    react_loop._resolve_skill_loads_post(ctx, state, lambda _m: None)
    candidate = _dispatch(ctx, state, "deploy", "c2")   # kept as SHORT candidate
    failing = _dispatch(ctx, state, "review", "c3")     # needs FULL → raises
    closes.clear()
    with patch.object(ex, "resolve_skill_load", side_effect=RuntimeError("boom")):
        with pytest.raises(RuntimeError):
            react_loop._resolve_skill_loads_pre(ctx, state, lambda _m: None)
    assert [p.result_ref for p in state.pending_skill_loads] == [candidate, failing]
    react_loop._finalize_pending_skill_loads(ctx, state, cancelled=False)
    assert candidate["content"] == failing["content"] == NOT_COMPLETED
    assert len(closes) == 2 and set(closes.values()) == {1}


def test_stage_c_exception_finalizes_the_in_flight_entry(ex, closes):
    ctx, state = _ctx(ex), _state()
    _dispatch(ctx, state, "deploy", "c1")
    react_loop._resolve_skill_loads_pre(ctx, state, lambda _m: None)
    react_loop._resolve_skill_loads_post(ctx, state, lambda _m: None)
    candidate = _dispatch(ctx, state, "deploy", "c2")
    react_loop._resolve_skill_loads_pre(ctx, state, lambda _m: None)
    assert [p.result_ref for p in state.pending_skill_loads] == [candidate]
    closes.clear()
    with patch.object(react_loop, "_skill_reuse_allowed", side_effect=RuntimeError("boom")):
        with pytest.raises(RuntimeError):
            react_loop._resolve_skill_loads_post(ctx, state, lambda _m: None)
    assert [p.result_ref for p in state.pending_skill_loads] == [candidate]
    react_loop._finalize_pending_skill_loads(ctx, state, cancelled=False)
    assert candidate["content"] == NOT_COMPLETED
    assert list(closes.values()) == [1]


def test_already_closed_span_is_not_closed_again(ex, closes):
    ctx, state = _ctx(ex), _state()
    message = _dispatch(ctx, state, "deploy", "c1")
    with patch.object(react_loop, "_record_tool_outcome", side_effect=RuntimeError("boom")):
        with pytest.raises(RuntimeError):
            react_loop._resolve_skill_loads_pre(ctx, state, lambda _m: None)
    react_loop._finalize_pending_skill_loads(ctx, state, cancelled=False)
    assert message["content"] == NOT_COMPLETED
    assert list(closes.values()) == [1]


def test_written_result_is_not_overwritten_after_a_later_failure(ex, closes):
    ctx, state = _ctx(ex), _state()
    message = _dispatch(ctx, state, "deploy", "c1")
    with patch.object(react_loop, "_check_doom_loop", side_effect=RuntimeError("boom")):
        with pytest.raises(RuntimeError):
            react_loop._resolve_skill_loads_pre(ctx, state, lambda _m: None)
    assert state.pending_skill_loads == []
    assert "[skill deploy activated · c1]" in message["content"]
    assert list(closes.values()) == [1]


# ---------------------------------------------------------------------------
# Finding 2: finalization never masks or skips cleanup
# ---------------------------------------------------------------------------

def test_close_failure_does_not_stop_later_entries(ex, closes):
    ctx, state = _ctx(ex), _state()
    a = _dispatch(ctx, state, "deploy", "c1")
    b = _dispatch(ctx, state, "review", "c2")
    real = ex.close_skill_load_span
    calls = []

    def flaky(skill_id, *args, **kwargs):
        calls.append(skill_id)
        if len(calls) == 1:
            raise RuntimeError("close failed")
        return real(skill_id, *args, **kwargs)

    with patch.object(ex, "close_skill_load_span", flaky):
        react_loop._finalize_pending_skill_loads(ctx, state, cancelled=False)
    assert a["content"] == b["content"] == NOT_COMPLETED
    assert calls == ["deploy", "review"]


def test_original_exception_survives_a_failing_finalizer(ex):
    ctx, state = _ctx(ex), _state()
    _dispatch(ctx, state, "deploy", "c1")
    with patch.object(react_loop, "_resolve_skill_loads_pre", side_effect=ValueError("original")), \
            patch.object(ex, "close_skill_load_span", side_effect=RuntimeError("close failed")):
        with pytest.raises(ValueError, match="original"):
            _run(ctx, state)


def test_finalizer_failure_does_not_skip_checkpoint_cleanup(ex):
    deleted: list[str] = []

    class _Store:
        def delete(self, trace_id, owner=None):
            deleted.append(trace_id)

    ctx, state = _ctx(ex, checkpoint_store=_Store(), checkpoint_enabled=True), _state()
    _dispatch(ctx, state, "deploy", "c1")
    ctx.owns_cancel_event = False

    def cancel(*_a, **_k):
        ctx.cancel_event.set()
        return react_loop._StepResult(early_return="[Cancelled]")

    with patch.object(react_loop, "_resolve_skill_loads_pre", side_effect=cancel), \
            patch.object(react_loop, "_finalize_pending_skill_loads", side_effect=RuntimeError("x")):
        assert _run(ctx, state) == "[Cancelled]"
    assert deleted == [ctx.trace_id]


def test_finalizer_failure_does_not_skip_the_child_drain(ex):
    ctx, state = _ctx(ex), _state()
    _dispatch(ctx, state, "deploy", "c1")
    with patch.object(react_loop, "_finalize_pending_skill_loads", side_effect=RuntimeError("x")), \
            patch.object(ex._supervisor, "drain_owned_children", return_value=[]) as drain, \
            patch.object(react_loop, "_resolve_skill_loads_pre", side_effect=ValueError("original")):
        with pytest.raises(ValueError, match="original"):
            _run(ctx, state)
    drain.assert_called_once()


# ---------------------------------------------------------------------------
# Terminal ownership across the depth-0 confirmation lifecycle
# ---------------------------------------------------------------------------

class _Deny:
    def request_confirmation(self, *_a) -> bool:
        return False


class _Boom:
    def request_confirmation(self, *_a) -> bool:
        raise RuntimeError("prompt failed")


def _staged_world(ex, tmp_path, confirmation):
    """Move ``deploy`` outside the policy zones so its load is staged."""
    outside = tmp_path / "outside"
    root = outside / "deploy"
    root.mkdir(parents=True)
    (root / "SKILL.md").write_text("---\nname: deploy\ndescription: d\n---\nbody\n")
    ex.skill_registry = SkillRegistry(str(outside))
    ctx = build_context(ScriptedLLM([_FINISH]), RecordingExecutor(), builtin_executor=ex,
                        confirmation=confirmation)
    return ctx, _state()


def _resolve_then_finalize(ctx, state, progress=lambda _m: None):
    try:
        react_loop._resolve_skill_loads_pre(ctx, state, progress)
    finally:
        react_loop._finalize_pending_skill_loads(ctx, state, cancelled=False)


def _fail_on(marker):
    def progress(message):
        if marker in message:
            raise RuntimeError("progress failed")
    return progress


def test_confirmed_execution_failure_closes_once(ex, tmp_path, closes):
    ctx, state = _staged_world(ex, tmp_path, _Operator())
    message = _dispatch(ctx, state, "deploy", "c1")
    closes.clear()
    with patch("builtin_executor.run_full_load", side_effect=RuntimeError("read failed")):
        with pytest.raises(RuntimeError, match="read failed"):
            _resolve_then_finalize(ctx, state)
    assert message["content"] == NOT_COMPLETED
    assert list(closes.values()) == [1]


def test_progress_failure_after_confirm_closes_once(ex, tmp_path, closes):
    ctx, state = _staged_world(ex, tmp_path, _Operator())
    _dispatch(ctx, state, "deploy", "c1")
    closes.clear()
    with pytest.raises(RuntimeError, match="progress failed"):
        _resolve_then_finalize(ctx, state, _fail_on("Confirmed"))
    assert list(closes.values()) == [1]


def test_progress_failure_after_cancel_closes_once(ex, tmp_path, closes):
    ctx, state = _staged_world(ex, tmp_path, _Deny())
    _dispatch(ctx, state, "deploy", "c1")
    closes.clear()
    with pytest.raises(RuntimeError, match="progress failed"):
        _resolve_then_finalize(ctx, state, _fail_on("Cancelled"))
    assert list(closes.values()) == [1]


def test_prompt_failure_before_any_terminal_is_finalized(ex, tmp_path, closes):
    ctx, state = _staged_world(ex, tmp_path, _Boom())
    message = _dispatch(ctx, state, "deploy", "c1")
    closes.clear()
    with pytest.raises(RuntimeError, match="prompt failed"):
        _resolve_then_finalize(ctx, state)
    assert message["content"] == NOT_COMPLETED
    assert list(closes.values()) == [1]


def test_expired_token_on_confirm_is_still_closed(ex, tmp_path, closes):
    ctx, state = _staged_world(ex, tmp_path, _Operator())
    _dispatch(ctx, state, "deploy", "c1")
    closes.clear()
    real_take = ex._pending_confirmations.take
    with patch.object(ex._pending_confirmations, "take",
                      side_effect=lambda t: (real_take(t), None)[1]):
        _resolve_then_finalize(ctx, state)
    assert list(closes.values()) == [1]


def test_expired_token_on_cancel_is_still_closed(ex, tmp_path, closes):
    ctx, state = _staged_world(ex, tmp_path, _Deny())
    _dispatch(ctx, state, "deploy", "c1")
    closes.clear()
    real_take = ex._pending_confirmations.take
    with patch.object(ex._pending_confirmations, "take",
                      side_effect=lambda t: (real_take(t), None)[1]):
        _resolve_then_finalize(ctx, state)
    assert list(closes.values()) == [1]
