"""skill_load activations across compaction and history conversion (group 6).

Compaction keeps its ADR-0043 retained tail; a pending load inside the tail
stays pending, one outside it is resolved FULL first, and no placeholder is
ever summarized. Activation records are pruned when their message is
summarized, replaced or altered, remapped through the JSON linearization,
and all dropped on any other reassignment of ``state.messages`` (design D4).
"""

from __future__ import annotations

import os
from unittest.mock import patch

import pytest

import react_loop
from confirmation import ConfirmationManager
from interfaces import ToolCall
from prompt_builder import estimate_messages_tokens
from react_loop import _LoopState, _dispatch_action, _result_sink
from skill_registry import SkillRegistry
from tests.execution_harness import RecordingExecutor, ScriptedLLM, build_context
from tests.test_file_tools_zone import _make_policy

PLACEHOLDER = react_loop._SKILL_LOAD_PLACEHOLDER
BODY = "deploy instructions " * 40
_FINISH = '{"action": "finish", "result": "done"}'


class _RecordingLLM(ScriptedLLM):
    """Provider double that records every compaction summary prompt."""

    def __init__(self, responses: list[str]) -> None:
        super().__init__(responses)
        self.summary_prompts: list[str] = []

    def chat(self, messages, system=None, progress_cb=None, json_mode=False) -> str:
        if not json_mode:
            self.summary_prompts.append(messages[0]["content"])
        return super().chat(messages, system=system, progress_cb=progress_cb, json_mode=json_mode)


class _Operator:
    def __init__(self) -> None:
        self.requests: list[str] = []

    def request_confirmation(self, token, tool_name, description, progress) -> bool:
        self.requests.append(tool_name)
        return True


@pytest.fixture
def ex(make_builtin_executor, tmp_path):
    policy = _make_policy(str(tmp_path))
    executor = make_builtin_executor(path_policy=policy)
    executor._coordinator = ConfirmationManager()
    os.makedirs(os.path.join(policy.skills_dir, "deploy"))
    with open(os.path.join(policy.skills_dir, "deploy", "SKILL.md"), "w", encoding="utf-8") as stream:
        stream.write(f"---\nname: deploy\ndescription: d\n---\n{BODY}\n")
    executor.skill_registry = SkillRegistry(policy.skills_dir)
    return executor


def _ctx(ex, llm=None, threshold: int = 1):
    llm = llm or _RecordingLLM([_FINISH])
    return build_context(
        llm, RecordingExecutor(), builtin_executor=ex, confirmation=_Operator(),
        compaction_threshold_tokens=threshold,
    )


def _state() -> _LoopState:
    return _LoopState(messages=[{"role": "user", "content": "goal"}], goal_idx=0, max_steps=8)


def _dispatch(ctx, state, call_id: str) -> dict:
    tc = ToolCall(id=call_id, name="skill_load", arguments={"id": "deploy"})
    action = {"action": "tool", "tool": "skill_load", "args": {"id": "deploy"}}
    _dispatch_action(ctx, action, _result_sink(state, tc), state, "goal", 0.0, lambda _m: None)
    return state.messages[-1]


def _filler(state, count: int = 3) -> None:
    for index in range(count):
        state.messages.append({"role": "user", "content": f"note {index}"})
        state.messages.append({"role": "assistant", "content": f"ack {index}"})


def _load_full(ctx, state, call_id: str) -> dict:
    message = _dispatch(ctx, state, call_id)
    assert react_loop._resolve_skill_loads_pre(ctx, state, lambda _m: None) is None
    assert react_loop._resolve_skill_loads_post(ctx, state, lambda _m: None) is None
    return message


def _compact(ctx, state) -> None:
    react_loop._prepare_request(ctx, state, "sys", 0)


def _activation_then_pending(ctx, state) -> tuple[dict, dict]:
    """A full c1 activation in the middle, filler, then a pending c2 in the tail."""
    first = _load_full(ctx, state, "c1")
    _filler(state)
    second = _dispatch(ctx, state, "c2")
    return first, second


# ---------------------------------------------------------------------------
# 6.1
# ---------------------------------------------------------------------------

def test_pending_entry_inside_the_tail_stays_pending_through_compaction(ex):
    ctx, state = _ctx(ex), _state()
    _first, second = _activation_then_pending(ctx, state)
    react_loop._resolve_skill_loads_pre(ctx, state, lambda _m: None)
    _compact(ctx, state)
    assert [p.result_ref for p in state.pending_skill_loads] == [second]
    assert second["content"] == PLACEHOLDER
    assert any(m is second for m in state.messages)


def test_summary_input_contains_no_placeholder(ex):
    llm = _RecordingLLM([_FINISH])
    ctx, state = _ctx(ex, llm), _state()
    _activation_then_pending(ctx, state)
    react_loop._resolve_skill_loads_pre(ctx, state, lambda _m: None)
    _compact(ctx, state)
    assert len(llm.summary_prompts) == 1
    assert PLACEHOLDER not in llm.summary_prompts[0]


def test_entry_forced_outside_the_tail_is_resolved_full_before_compaction(ex):
    llm = _RecordingLLM([_FINISH])
    ctx, state = _ctx(ex, llm), _state()
    _filler(state, 1)
    pending = _dispatch(ctx, state, "c1")
    _filler(state)  # test-constructed: the pending span is pushed into the middle
    react_loop._resolve_skill_loads_pre(ctx, state, lambda _m: None)
    assert state.pending_skill_loads == []
    assert "[skill deploy activated · c1]" in pending["content"]
    _compact(ctx, state)
    assert PLACEHOLDER not in llm.summary_prompts[0]


# ---------------------------------------------------------------------------
# 6.2
# ---------------------------------------------------------------------------

def test_summarized_activation_demotes_the_pending_entry_to_full(ex):
    ctx, state = _ctx(ex), _state()
    _first, second = _activation_then_pending(ctx, state)
    react_loop._resolve_skill_loads_pre(ctx, state, lambda _m: None)
    _compact(ctx, state)
    react_loop._resolve_skill_loads_post(ctx, state, lambda _m: None)
    assert "[skill deploy activated · c2]" in second["content"]


def test_summarized_activation_record_is_pruned_at_publication(ex):
    ctx, state = _ctx(ex), _state()
    _load_full(ctx, state, "c1")
    _filler(state)
    _compact(ctx, state)
    assert state.skill_activations == {}


def test_demotion_replaces_the_record_with_the_new_activation(ex):
    ctx, state = _ctx(ex), _state()
    _first, second = _activation_then_pending(ctx, state)
    react_loop._resolve_skill_loads_pre(ctx, state, lambda _m: None)
    _compact(ctx, state)
    react_loop._resolve_skill_loads_post(ctx, state, lambda _m: None)
    assert state.skill_activations["deploy"].result_ref is second


# ---------------------------------------------------------------------------
# 6.3
# ---------------------------------------------------------------------------

def test_intact_record_in_the_tail_survives_repeated_compactions(ex):
    llm = _RecordingLLM([_FINISH])
    ctx, state = _ctx(ex, llm), _state()
    first = _load_full(ctx, state, "c1")
    for round_ in range(3):
        call_index = next(i for i, m in enumerate(state.messages) if m is first) - 1
        for offset, role in enumerate(("user", "assistant", "user", "assistant")):
            state.messages.insert(call_index + offset, {"role": role, "content": f"r{round_}-{offset}"})
        _compact(ctx, state)
        assert len(llm.summary_prompts) == round_ + 1
        assert state.skill_activations["deploy"].result_ref is first


def test_record_is_pruned_once_a_later_compaction_summarizes_it(ex):
    ctx, state = _ctx(ex), _state()
    _filler(state)
    _load_full(ctx, state, "c1")
    _compact(ctx, state)
    assert "deploy" in state.skill_activations
    _filler(state)
    _compact(ctx, state)
    assert state.skill_activations == {}


def test_replaced_message_drops_the_record(ex):
    ctx, state = _ctx(ex, threshold=10**9), _state()
    first = _load_full(ctx, state, "c1")
    index = next(i for i, m in enumerate(state.messages) if m is first)
    state.messages[index] = dict(first)
    _dispatch(ctx, state, "c2")
    react_loop._resolve_skill_loads_pre(ctx, state, lambda _m: None)
    assert state.skill_activations["deploy"].call_id == "c2"


def test_altered_message_drops_the_record(ex):
    ctx, state = _ctx(ex, threshold=10**9), _state()
    first = _load_full(ctx, state, "c1")
    first["content"] += " (edited)"
    react_loop._prune_skill_activations(state)
    assert state.skill_activations == {}


def test_other_reassignment_of_messages_drops_all_records(ex):
    ctx, state = _ctx(ex, threshold=10**9), _state()
    _load_full(ctx, state, "c1")
    state.messages = list(state.messages)
    react_loop._prune_skill_activations(state)
    assert state.skill_activations == {}


def test_compaction_without_a_middle_keeps_records(ex):
    ctx, state = _ctx(ex), _state()
    first = _load_full(ctx, state, "c1")
    _compact(ctx, state)
    assert state.skill_activations["deploy"].result_ref is first


# ---------------------------------------------------------------------------
# 6.4 Remap through linearization
# ---------------------------------------------------------------------------

def test_linearization_remaps_the_record_to_the_converted_message(ex):
    ctx, state = _ctx(ex, threshold=10**9), _state()
    first = _load_full(ctx, state, "c1")
    linearized = react_loop._linearize_native_turns(state.messages)
    react_loop._adopt_linearized_messages(state, linearized)
    record = state.skill_activations["deploy"]
    assert state.messages is linearized
    assert record.result_ref is linearized[-1]
    assert record.result_ref["role"] == "user"
    assert record.expected_content == first["content"]


def test_linearization_with_changed_content_drops_the_record(ex):
    ctx, state = _ctx(ex, threshold=10**9), _state()
    _load_full(ctx, state, "c1")
    linearized = react_loop._linearize_native_turns(state.messages)
    linearized[-1] = {"role": "user", "content": "different"}
    react_loop._adopt_linearized_messages(state, linearized)
    assert state.skill_activations == {}


def test_linearization_with_an_unexpected_role_drops_the_record(ex):
    ctx, state = _ctx(ex, threshold=10**9), _state()
    first = _load_full(ctx, state, "c1")
    linearized = react_loop._linearize_native_turns(state.messages)
    linearized[-1] = {"role": "assistant", "content": first["content"]}
    react_loop._adopt_linearized_messages(state, linearized)
    assert state.skill_activations == {}


def test_linearization_with_a_different_length_drops_the_record(ex):
    ctx, state = _ctx(ex, threshold=10**9), _state()
    _load_full(ctx, state, "c1")
    linearized = react_loop._linearize_native_turns(state.messages)[1:]
    react_loop._adopt_linearized_messages(state, linearized)
    assert state.skill_activations == {}


# ---------------------------------------------------------------------------
# 6.5 Budget behaviour
# ---------------------------------------------------------------------------

def _step(ctx, state):
    with patch("react_loop._build_system_prompt", return_value=("sys", None)):
        return react_loop._run_single_step(ctx, state, "sys", "goal", 0.0, lambda _m: None, False)


def test_stage_c_demotion_is_not_recompacted_in_the_same_step(ex):
    llm = _RecordingLLM([_FINISH])
    ctx, state = _ctx(ex, llm), _state()
    _first, second = _activation_then_pending(ctx, state)
    state.step = 1
    _step(ctx, state)
    assert len(llm.summary_prompts) == 1
    sent = [m["content"] for m in llm.calls[0].messages]
    assert any("[skill deploy activated · c2]" in content for content in sent)


def test_next_step_estimate_includes_the_demoted_body(ex):
    llm = _RecordingLLM(['{"action": "tool", "tool": "memory_write", "args": {}}', _FINISH])
    ctx, state = _ctx(ex, llm), _state()
    _activation_then_pending(ctx, state)
    state.step = 1
    estimates: list[int] = []
    real = react_loop.maybe_compact

    def spy(messages, *args, **kwargs):
        estimates.append(kwargs["input_tokens"])
        return real(messages, *args, **kwargs)

    with patch.object(react_loop, "maybe_compact", spy):
        _step(ctx, state)
        assert any("[skill deploy activated · c2]" in str(m.get("content")) for m in state.messages)
        after_first = estimate_messages_tokens(state.messages, "sys", model="test-model")
        _step(ctx, state)
    assert estimates[1] >= after_first
