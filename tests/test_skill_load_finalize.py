"""Exit finalization, checkpoints and resume for ``skill_load`` (group 8).

Every exit before resolution writes a fixed text into each pending placeholder
before any recovery checkpoint or history is saved; the inactivity nudge is not
an exit. Activations are never checkpointed or restored, so a resumed run, a
fresh run and a sub-agent each start with no active skills (design D6, D10).
The provider, checkpoint store and operator prompt are the substituted
boundaries.
"""

from __future__ import annotations

import json
import os
import threading
from unittest.mock import MagicMock, patch

import httpx
import pytest

import react_loop
from confirmation import ConfirmationManager
from context_manager import validate_native_history
from interfaces import ToolCall
from llm_client import LLMCancelledError
from react_loop import _LoopState, _dispatch_action, _result_sink
from skill_registry import SkillRegistry
from tests.execution_harness import RecordingExecutor, ScriptedLLM, build_context
from tests.test_file_tools_zone import _make_policy

PLACEHOLDER = react_loop._SKILL_LOAD_PLACEHOLDER
CANCELLED_TEXT = "skill_load cancelled before completion."
NOT_COMPLETED_TEXT = "skill_load not completed; call skill_load again if still needed."
_LOAD = '{"action": "tool", "tool": "skill_load", "args": {"id": "deploy"}}'
_FINISH = '{"action": "finish", "result": "done"}'


class _Operator:
    def __init__(self, approve: bool = True, on_request=None) -> None:
        self.approve = approve
        self.on_request = on_request
        self.requests: list[str] = []

    def request_confirmation(self, token, tool_name, description, progress) -> bool:
        self.requests.append(tool_name)
        if self.on_request is not None:
            self.on_request()
        return self.approve


class _Store:
    """Checkpoint store boundary: records every saved checkpoint as JSON text."""

    def __init__(self) -> None:
        self.saved: list[dict] = []

    def save(self, trace_id, checkpoint, owner=None) -> bool:
        self.saved.append(json.loads(json.dumps(checkpoint, default=str)))
        return True

    def delete(self, trace_id, owner=None) -> None:
        pass


@pytest.fixture
def world(make_builtin_executor, tmp_path):
    tmp = str(tmp_path)
    policy = _make_policy(tmp)
    ex = make_builtin_executor(path_policy=policy)
    ex._coordinator = ConfirmationManager()
    roots = {"allowed": policy.skills_dir, "unrecognised": os.path.join(tmp, "ext_skills")}
    for root in roots.values():
        os.makedirs(os.path.join(root, "deploy"))
        with open(os.path.join(root, "deploy", "SKILL.md"), "w", encoding="utf-8") as stream:
            stream.write("---\nname: deploy\ndescription: d\n---\ndeploy instructions\n")

    def use(tier: str) -> None:
        ex.skill_registry = SkillRegistry(roots[tier])

    return ex, use


def _ctx(ex, llm=None, operator=None, **overrides):
    return build_context(
        llm or ScriptedLLM([_FINISH]), RecordingExecutor(), builtin_executor=ex,
        confirmation=operator or _Operator(), **overrides,
    )


def _state() -> _LoopState:
    return _LoopState(messages=[{"role": "user", "content": "goal"}], goal_idx=0, max_steps=8)


def _dispatch(ctx, state, call_id: str = "c1") -> dict:
    tc = ToolCall(id=call_id, name="skill_load", arguments={"id": "deploy"})
    action = {"action": "tool", "tool": "skill_load", "args": {"id": "deploy"}}
    _dispatch_action(ctx, action, _result_sink(state, tc), state, "goal", 0.0, lambda _m: None)
    return state.messages[-1]


def _run(ctx, state=None, progress=None):
    with patch("react_loop._build_system_prompt", return_value=("sys", None)):
        return react_loop.react_loop(
            ctx, "goal", progress_callback=progress or (lambda _m: None), initial_state=state,
        )


def _after_dispatch(action):
    """Progress callback that runs *action* once the skill_load dispatch is announced."""
    def progress(message: str) -> None:
        if "Running tool: `skill_load`" in message:
            action()
    return progress


def _step(ctx, state):
    return react_loop._run_single_step(ctx, state, "sys", "goal", 0.0, lambda _m: None, False)


def _pending_short_candidate(ctx, state) -> dict:
    """A FULL c1 activation then a pending c2 that stage A keeps as a SHORT candidate."""
    _dispatch(ctx, state, "c1")
    react_loop._resolve_skill_loads_pre(ctx, state, lambda _m: None)
    react_loop._resolve_skill_loads_post(ctx, state, lambda _m: None)
    return _dispatch(ctx, state, "c2")


def _checkpoint_texts(store: _Store) -> list[str]:
    return [json.dumps(saved, ensure_ascii=False) for saved in store.saved]


# ---------------------------------------------------------------------------
# 8.1 Checkpoints
# ---------------------------------------------------------------------------

def _eligible(ctx, store: _Store) -> None:
    ctx.checkpoint_store, ctx.checkpoint_enabled = store, True
    ctx.checkpoint_recovery_eligible = True


def test_preparation_failure_checkpoint_holds_the_not_completed_text(world):
    ex, use = world
    use("allowed")
    store = _Store()
    ctx, state = _ctx(ex), _state()
    _eligible(ctx, store)
    pending = _pending_short_candidate(ctx, state)
    state.step = 1
    with patch.object(react_loop, "_prepare_request", side_effect=httpx.ConnectError("down")):
        _step(ctx, state)
    assert pending["content"] == NOT_COMPLETED_TEXT
    [saved] = store.saved
    tool = [m for m in saved["messages"] if m.get("tool_call_id") == "c2"]
    assert [m["content"] for m in tool] == [NOT_COMPLETED_TEXT]
    validate_native_history(saved["messages"])


def test_request_failure_checkpoint_holds_no_placeholder(world):
    ex, use = world
    use("allowed")
    store = _Store()

    class _Failing(ScriptedLLM):
        def chat(self, messages, system=None, progress_cb=None, json_mode=False):
            raise httpx.ConnectError("down")

    ctx, state = _ctx(ex, _Failing([_FINISH]), max_retries=0), _state()
    _eligible(ctx, store)
    _dispatch(ctx, state, "c1")
    state.step = 1
    _step(ctx, state)
    assert store.saved
    assert PLACEHOLDER not in _checkpoint_texts(store)[0]
    assert "[skill deploy activated · c1]" in _checkpoint_texts(store)[0]


def test_checkpoint_never_contains_activation_fields(world):
    ex, use = world
    use("allowed")
    store = _Store()
    ctx, state = _ctx(ex), _state()
    _eligible(ctx, store)
    _pending_short_candidate(ctx, state)
    state.step = 1
    with patch.object(react_loop, "_prepare_request", side_effect=httpx.ConnectError("down")):
        _step(ctx, state)
    text = _checkpoint_texts(store)[0]
    for field in ("pending_skill_loads", "skill_activations", "skill_short_refs", "skill_messages_list", PLACEHOLDER):
        assert field not in text


# ---------------------------------------------------------------------------
# 8.2 Exit paths
# ---------------------------------------------------------------------------

def test_cancellation_before_resolution_finalizes_with_the_cancelled_text(world):
    ex, use = world
    use("allowed")
    state = _state()
    ctx = _ctx(ex, ScriptedLLM([_LOAD, _FINISH]))
    result = _run(ctx, state, _after_dispatch(ctx.cancel_event.set))
    tool = [m for m in state.messages if m.get("role") == "user" and "skill_load" in str(m.get("content"))]
    assert result == "[Cancelled]"
    assert tool[-1]["content"] == CANCELLED_TEXT
    assert state.pending_skill_loads == []


def test_operator_denial_finalizes_later_pending_entries_as_cancelled(world):
    ex, use = world
    use("unrecognised")
    ctx, state = _ctx(ex, operator=_Operator(approve=False)), _state()
    first = _dispatch(ctx, state, "c1")
    second = _dispatch(ctx, state, "c2")
    result = _run(ctx, state)
    assert result == "⚠️ Task stopped by operator."
    assert "Operation cancelled by the operator" in first["content"]
    assert second["content"] == CANCELLED_TEXT


def test_mcp_latch_finalizes_with_the_not_completed_text(world):
    ex, use = world
    use("allowed")
    state = _state()
    ctx = _ctx(ex, ScriptedLLM([_LOAD, _FINISH]))
    _run(ctx, state, _after_dispatch(ctx.mcp_uncertainty._latch_from_settlement))
    assert state.messages[-1]["content"] == NOT_COMPLETED_TEXT
    assert state.pending_skill_loads == []


def test_cancelled_preparation_finalizes_with_the_cancelled_text(world):
    ex, use = world
    use("allowed")
    ctx, state = _ctx(ex), _state()
    pending = _pending_short_candidate(ctx, state)

    def cancel(*_a, **_k):
        ctx.cancel_event.set()
        raise LLMCancelledError("cancelled")

    with patch.object(react_loop, "_prepare_request", side_effect=cancel):
        ctx.owns_cancel_event = False
        _run(ctx, state)
    assert pending["content"] == CANCELLED_TEXT


def test_unexpected_exception_finalizes_with_the_not_completed_text(world):
    ex, use = world
    use("allowed")
    ctx, state = _ctx(ex), _state()
    pending = _pending_short_candidate(ctx, state)
    with patch.object(react_loop, "_prepare_request", side_effect=RuntimeError("boom")):
        with pytest.raises(RuntimeError):
            _run(ctx, state)
    assert pending["content"] == NOT_COMPLETED_TEXT


def test_finalization_records_no_activation(world):
    ex, use = world
    use("allowed")
    state = _state()
    ctx = _ctx(ex, ScriptedLLM([_LOAD, _FINISH]))
    _run(ctx, state, _after_dispatch(ctx.cancel_event.set))
    assert state.skill_activations == {}


def test_inactivity_nudge_keeps_entries_pending(world):
    ex, use = world
    use("allowed")
    ctx, state = _ctx(ex, inactivity_warn_minutes=1), _state()
    pending = _dispatch(ctx, state)
    state.step, state.last_action_time = 2, 0.0
    result = _step(ctx, state)
    assert result.should_continue is True
    assert pending["content"] == PLACEHOLDER
    assert len(state.pending_skill_loads) == 1


def test_short_term_history_never_receives_a_placeholder(world):
    ex, use = world
    use("allowed")
    short_term = MagicMock()
    short_term.get_messages.return_value = []
    ctx = _ctx(ex, ScriptedLLM([_LOAD, _FINISH]), short_term=short_term)
    _run(ctx)
    stored = [str(c.args) for c in short_term.add.call_args_list]
    assert stored and not any(PLACEHOLDER in text for text in stored)


# ---------------------------------------------------------------------------
# 8.3 Restored and independent runs resolve FULL
# ---------------------------------------------------------------------------

_RESTORED_ACTIVATION = "Tool 'skill_load' succeeded:\n[skill deploy activated · old]\n\ndeploy instructions\n"


def test_resume_from_a_checkpoint_with_a_full_activation_resolves_full(world):
    ex, use = world
    use("allowed")
    llm = ScriptedLLM([_LOAD, _FINISH])
    restored = _LoopState(
        messages=[
            {"role": "user", "content": "goal"},
            {"role": "assistant", "content": _LOAD},
            {"role": "user", "content": _RESTORED_ACTIVATION},
        ],
        goal_idx=0, max_steps=8,
    )
    _run(_ctx(ex, llm), restored)
    assert any("[skill deploy activated · sk_" in m["content"] for m in llm.calls[-1].messages)


def test_fresh_run_with_persisted_history_resolves_full(world):
    ex, use = world
    use("allowed")
    short_term = MagicMock()
    short_term.get_messages.return_value = [
        {"role": "user", "content": "earlier"},
        {"role": "assistant", "content": _RESTORED_ACTIVATION},
    ]
    llm = ScriptedLLM([_LOAD, _FINISH])
    _run(_ctx(ex, llm, short_term=short_term))
    assert any("[skill deploy activated · sk_" in m["content"] for m in llm.calls[-1].messages)


def test_sub_agent_with_the_parent_active_resolves_full(world):
    ex, use = world
    use("allowed")
    parent_ctx, parent = _ctx(ex), _state()
    _dispatch(parent_ctx, parent, "c1")
    react_loop._resolve_skill_loads_pre(parent_ctx, parent, lambda _m: None)
    react_loop._resolve_skill_loads_post(parent_ctx, parent, lambda _m: None)
    assert "deploy" in parent.skill_activations
    llm = ScriptedLLM([_LOAD, _FINISH])
    child = _ctx(ex, llm, depth=1, label="sa-child", cancel_event=threading.Event())
    _run(child)
    assert any("[skill deploy activated · sk_" in m["content"] for m in llm.calls[-1].messages)
