"""Phase-2 resolution, reuse and intact verification for ``skill_load`` (group 5).

Pending loads are resolved before the step's model request: stage A (before
compaction) resolves FULL anything that cannot be reused, stage C (after
compaction) answers SHORT only when the same-ID activation is intact in both
wire forms and the non-prompting re-check passes (design D3, D5). The real
executor, path policy and grant ledger are used; the operator prompt is the
only substituted boundary.
"""

from __future__ import annotations

import contextlib
import os
import threading
from unittest.mock import MagicMock, patch

import pytest

import react_loop
from builtin_executor import ScheduledToolDispatch
from confirmation import ConfirmationManager, GrantLifetime
from interfaces import ToolCall
from react_loop import ReactContext, _LoopState, _dispatch_action, _result_sink
from skill_registry import SkillRegistry
from tests.execution_harness import RecordingExecutor, ScriptedLLM, build_context
from tests.test_file_tools_zone import _make_policy

SHORT_PREFIX = "Skill `deploy` is already active in this conversation (loaded by call `"


class _Operator:
    """Operator prompt boundary: answers every confirmation with ``approve``."""

    def __init__(self, approve: bool = True) -> None:
        self.approve = approve
        self.requests: list[str] = []

    def request_confirmation(self, token, tool_name, description, progress) -> bool:
        self.requests.append(tool_name)
        return self.approve


def _write_skill(root: str, name: str = "deploy") -> None:
    os.makedirs(os.path.join(root, name), exist_ok=True)
    with open(os.path.join(root, name, "SKILL.md"), "w", encoding="utf-8") as stream:
        stream.write(f"---\nname: {name}\ndescription: d\n---\n{name} instructions\n")


@pytest.fixture
def world(make_builtin_executor, tmp_path):
    """Executor with a real policy and coordinator; ``use(tier)`` picks the skill root."""
    tmp = str(tmp_path)
    policy = _make_policy(tmp)
    ex = make_builtin_executor(path_policy=policy)
    ex._coordinator = ConfirmationManager()
    roots = {"allowed": policy.skills_dir, "unrecognised": os.path.join(tmp, "ext_skills")}
    for root in roots.values():
        _write_skill(root)
        _write_skill(root, "review")

    def use(tier: str) -> str:
        ex.skill_registry = SkillRegistry(roots[tier])
        return os.path.dirname(os.path.realpath(ex.skill_registry.get("deploy").skill_md_path))

    return ex, use


def _ctx(builtin, operator: _Operator | None = None) -> ReactContext:
    return ReactContext(
        llm=MagicMock(), tool_index=MagicMock(), memory=MagicMock(),
        builtin_executor=builtin, mcp_manager=None, skill_registry=None,
        cancel_event=threading.Event(), confirmation=operator or _Operator(),
    )


def _state() -> _LoopState:
    return _LoopState(messages=[{"role": "user", "content": "goal"}], goal_idx=0, max_steps=8)


def _dispatch(ctx, state, skill_id: str, call_id: str) -> dict:
    """Dispatch a native skill_load; return its result message."""
    tc = ToolCall(id=call_id, name="skill_load", arguments={"id": skill_id})
    action = {"action": "tool", "tool": "skill_load", "args": {"id": skill_id}}
    _dispatch_action(ctx, action, _result_sink(state, tc), state, "goal", 0.0, lambda _m: None)
    return state.messages[-1]


def _resolve(ctx, state):
    """Run stage A then stage C (no compaction in between)."""
    early = react_loop._resolve_skill_loads_pre(ctx, state, lambda _m: None)
    if early is not None:
        return early
    return react_loop._resolve_skill_loads_post(ctx, state, lambda _m: None)


@contextlib.contextmanager
def _patched_opens(opened: list[str]):
    """Record SKILL.md opens through ``open`` and ``os.open``."""
    real_open, real_os_open = open, os.open

    def counting(file, *args, **kwargs):
        if str(file).endswith("SKILL.md"):
            opened.append(str(file))
        return real_open(file, *args, **kwargs)

    def counting_os(file, *args, **kwargs):
        if str(file).endswith("SKILL.md"):
            opened.append(str(file))
        return real_os_open(file, *args, **kwargs)

    with patch("builtins.open", counting), patch("os.open", counting_os):
        yield


def _skill_opens():
    """Count SKILL.md opens during the block."""
    opened: list[str] = []
    return opened, _patched_opens(opened)


def _load_full(ctx, state, call_id: str = "c1") -> dict:
    message = _dispatch(ctx, state, "deploy", call_id)
    assert _resolve(ctx, state) is None
    return message


# ---------------------------------------------------------------------------
# 5.1
# ---------------------------------------------------------------------------

def test_first_load_resolves_full_into_the_placeholder(world):
    ex, use = world
    use("allowed")
    ctx, state = _ctx(ex), _state()
    message = _load_full(ctx, state)
    assert "[skill deploy activated · c1]" in message["content"]
    assert state.pending_skill_loads == []


def test_full_load_records_an_activation_tied_to_the_message(world):
    ex, use = world
    use("allowed")
    ctx, state = _ctx(ex), _state()
    message = _load_full(ctx, state)
    activation = state.skill_activations["deploy"]
    assert activation.result_ref is message
    assert activation.expected_content == message["content"]
    assert activation.call_id == "c1"


def test_intact_allowed_activation_resolves_short(world):
    ex, use = world
    use("allowed")
    ctx, state = _ctx(ex), _state()
    _load_full(ctx, state)
    second = _dispatch(ctx, state, "deploy", "c2")
    assert _resolve(ctx, state) is None
    assert (
        SHORT_PREFIX + "c1`); its instructions above still apply." in second["content"]
    )


def test_short_resolution_opens_no_file(world):
    ex, use = world
    use("allowed")
    ctx, state = _ctx(ex), _state()
    _load_full(ctx, state)
    _dispatch(ctx, state, "deploy", "c2")
    opened, guard = _skill_opens()
    with guard:
        _resolve(ctx, state)
    assert opened == []


def test_short_resolution_requests_no_confirmation(world):
    ex, use = world
    directory = use("unrecognised")
    ex._coordinator.add_grant("skill_load", directory, GrantLifetime.SESSION)
    operator = _Operator()
    ctx, state = _ctx(ex, operator), _state()
    _load_full(ctx, state)
    second = _dispatch(ctx, state, "deploy", "c2")
    _resolve(ctx, state)
    assert operator.requests == []
    assert SHORT_PREFIX in second["content"]


def test_short_resolution_keeps_the_original_activation(world):
    ex, use = world
    use("allowed")
    ctx, state = _ctx(ex), _state()
    first = _load_full(ctx, state)
    _dispatch(ctx, state, "deploy", "c2")
    _resolve(ctx, state)
    assert state.skill_activations["deploy"].result_ref is first


def test_expired_prompt_grant_forces_the_full_path(world):
    ex, use = world
    directory = use("unrecognised")
    ex._coordinator.add_grant("skill_load", directory, GrantLifetime.PROMPT)
    operator = _Operator(approve=True)
    ctx, state = _ctx(ex, operator), _state()
    _load_full(ctx, state)
    ex._coordinator.grant_ledger.clear_prompt_scope()
    second = _dispatch(ctx, state, "deploy", "c2")
    _resolve(ctx, state)
    assert operator.requests == ["skill_load"]
    assert "[skill deploy activated · c2]" in second["content"]


def test_denied_load_records_no_activation(world):
    ex, use = world
    use("unrecognised")
    ctx, state = _ctx(ex, _Operator(approve=False)), _state()
    message = _dispatch(ctx, state, "deploy", "c1")
    _resolve(ctx, state)
    assert state.skill_activations == {}
    assert "Operation cancelled by the operator" in message["content"]


def test_denial_stops_the_run(world):
    ex, use = world
    use("unrecognised")
    ctx, state = _ctx(ex, _Operator(approve=False)), _state()
    _dispatch(ctx, state, "deploy", "c1")
    result = _resolve(ctx, state)
    assert result is not None and result.should_continue is False
    assert state.operator_cancelled is True


def test_refused_load_records_no_activation(world):
    ex, use = world
    use("allowed")
    ctx, state = _ctx(ex), _state()
    _dispatch(ctx, state, "deploy", "c1")
    ex.path_policy = None
    _resolve(ctx, state)
    assert state.skill_activations == {}


def test_failed_read_records_no_activation(world):
    ex, use = world
    directory = use("allowed")
    ctx, state = _ctx(ex), _state()
    _dispatch(ctx, state, "deploy", "c1")
    os.remove(os.path.join(directory, "SKILL.md"))
    _resolve(ctx, state)
    assert state.skill_activations == {}


def test_file_read_of_skill_md_never_satisfies_an_activation(world):
    ex, use = world
    directory = use("allowed")
    ctx, state = _ctx(ex), _state()
    read = ex.execute("file_read", {"path": os.path.join(directory, "SKILL.md")})
    state.messages.append({"role": "user", "content": read["output"]})
    message = _load_full(ctx, state)
    assert "[skill deploy activated · c1]" in message["content"]


def test_file_read_of_skill_md_never_creates_an_activation(world):
    ex, use = world
    directory = use("allowed")
    ctx, state = _ctx(ex), _state()
    action = {"action": "tool", "tool": "file_read", "args": {"path": os.path.join(directory, "SKILL.md")}}
    _dispatch_action(ctx, action, _result_sink(state), state, "goal", 0.0, lambda _m: None)
    assert state.skill_activations == {}


def test_file_read_of_skill_md_never_consumes_an_activation(world):
    ex, use = world
    directory = use("allowed")
    ctx, state = _ctx(ex), _state()
    first = _load_full(ctx, state)
    action = {"action": "tool", "tool": "file_read", "args": {"path": os.path.join(directory, "SKILL.md")}}
    _dispatch_action(ctx, action, _result_sink(state), state, "goal", 0.0, lambda _m: None)
    assert state.skill_activations["deploy"].result_ref is first


class _ManglingMessage(dict):
    """A result message whose stored content differs from what was written."""

    def __setitem__(self, key, value):
        if key == "content" and isinstance(value, str) and "activated" in value:
            value = value[:20]
        super().__setitem__(key, value)


def test_activation_requires_the_inserted_content_to_equal_the_full_text(world):
    ex, use = world
    use("allowed")
    ctx, state = _ctx(ex), _state()
    _dispatch(ctx, state, "deploy", "c1")
    mangled = _ManglingMessage(state.messages[-1])
    state.messages[-1] = mangled
    state.pending_skill_loads[0].result_ref = mangled
    _resolve(ctx, state)
    assert state.skill_activations == {}


def test_altered_activation_message_is_not_reused(world):
    ex, use = world
    use("allowed")
    ctx, state = _ctx(ex), _state()
    first = _load_full(ctx, state)
    first["content"] = first["content"] + " edited"
    second = _dispatch(ctx, state, "deploy", "c2")
    _resolve(ctx, state)
    assert "[skill deploy activated · c2]" in second["content"]


def test_scheduled_view_never_reuses_on_a_grant(world):
    ex, use = world
    directory = use("unrecognised")
    ex._coordinator.add_grant("skill_load", directory, GrantLifetime.SESSION)
    view = ScheduledToolDispatch(ex)
    assert view.skill_load_reuse_allowed("deploy", caller_depth=0, caller_tag="") is False


def test_scheduled_view_denies_full_load_on_a_grant(world):
    ex, use = world
    directory = use("unrecognised")
    ex._coordinator.add_grant("skill_load", directory, GrantLifetime.SESSION)
    view = ScheduledToolDispatch(ex)
    result = view.resolve_skill_load("deploy", "c1")
    assert result["error_type"] == "scheduled_approval_denied"


def test_resolution_counts_the_tool_once(world):
    ex, use = world
    use("allowed")
    ctx, state = _ctx(ex), _state()
    _load_full(ctx, state)
    assert (state.tool_calls, state.tool_failures) == (1, 0)


def test_repeated_identical_failures_trigger_the_doom_loop(world):
    ex, use = world
    use("allowed")
    ctx, state = _ctx(ex), _state()
    state._last_tool_fail_key = ""
    ex.path_policy = None
    result = None
    for index in range(3):
        _dispatch(ctx, state, "deploy", f"c{index}")
        result = _resolve(ctx, state)
    assert result is not None and "Agent stuck" in (result.early_return or "")


# ---------------------------------------------------------------------------
# 5.2
# ---------------------------------------------------------------------------

def test_multiple_loads_resolve_in_dispatch_order(world):
    ex, use = world
    use("allowed")
    ctx, state = _ctx(ex), _state()
    review = _dispatch(ctx, state, "review", "c1")
    deploy = _dispatch(ctx, state, "deploy", "c2")
    traced: list[str] = []
    real = react_loop._record_tool_outcome

    def record(ctx_, state_, tool, args, *rest, **kwargs):
        traced.append(args["id"])
        return real(ctx_, state_, tool, args, *rest, **kwargs)

    with patch.object(react_loop, "_record_tool_outcome", record):
        _resolve(ctx, state)
    assert traced == ["review", "deploy"]
    assert "[skill review activated · c1]" in review["content"]
    assert "[skill deploy activated · c2]" in deploy["content"]


def test_later_same_id_entry_goes_short_against_an_earlier_full_in_the_same_pass(world):
    ex, use = world
    use("allowed")
    ctx, state = _ctx(ex), _state()
    first = _dispatch(ctx, state, "deploy", "c1")
    second = _dispatch(ctx, state, "deploy", "c2")
    _resolve(ctx, state)
    assert "[skill deploy activated · c1]" in first["content"]
    assert SHORT_PREFIX + "c1`)" in second["content"]


# ---------------------------------------------------------------------------
# End-to-end: the next model request carries the resolved text
# ---------------------------------------------------------------------------

_LOAD = '{"action": "tool", "tool": "skill_load", "args": {"id": "deploy"}}'
_FINISH = '{"action": "finish", "result": "done"}'


def test_json_run_sends_full_then_short_and_never_the_placeholder(world):
    ex, use = world
    use("allowed")
    llm = ScriptedLLM([_LOAD, _LOAD, _FINISH])
    ctx = build_context(llm, RecordingExecutor(), builtin_executor=ex, confirmation=_Operator())
    with patch("react_loop._build_system_prompt", return_value=("sys", None)):
        react_loop.react_loop(ctx, "goal", progress_callback=lambda _m: None)
    sent = [[m["content"] for m in call.messages] for call in llm.calls]
    assert not any(react_loop._SKILL_LOAD_PLACEHOLDER in c for call in sent for c in call)
    assert any("[skill deploy activated · sk_" in c for c in sent[1])
    assert any(c.startswith("Tool 'skill_load' succeeded:\n" + SHORT_PREFIX) for c in sent[2])


# ---------------------------------------------------------------------------
# 5.4 Send-time invariant in _request_turn
# ---------------------------------------------------------------------------

def _json_ctx(builtin, llm) -> ReactContext:
    return build_context(llm, RecordingExecutor(), builtin_executor=builtin, confirmation=_Operator())


def test_send_with_a_pending_load_is_a_programmer_error(world):
    ex, use = world
    use("allowed")
    llm = ScriptedLLM([_FINISH])
    ctx, state = _json_ctx(ex, llm), _state()
    _dispatch(ctx, state, "deploy", "c1")
    with pytest.raises(AssertionError):
        react_loop._request_turn(ctx, state, "sys", lambda _m: None)
    assert llm.calls == []


def test_send_with_a_broken_short_activation_is_a_programmer_error(world):
    ex, use = world
    use("allowed")
    llm = ScriptedLLM([_FINISH])
    ctx, state = _json_ctx(ex, llm), _state()
    first = _load_full(ctx, state)
    _dispatch(ctx, state, "deploy", "c2")
    _resolve(ctx, state)
    first["content"] = "altered after stage C"
    with pytest.raises(AssertionError):
        react_loop._request_turn(ctx, state, "sys", lambda _m: None)
    assert llm.calls == []


def test_send_with_an_intact_short_activation_proceeds(world):
    ex, use = world
    use("allowed")
    llm = ScriptedLLM([_FINISH])
    ctx, state = _json_ctx(ex, llm), _state()
    _load_full(ctx, state)
    _dispatch(ctx, state, "deploy", "c2")
    _resolve(ctx, state)
    turn = react_loop._request_turn(ctx, state, "sys", lambda _m: None)
    assert turn.early_return is None
    assert len(llm.calls) == 1


class _AssertingLLM(ScriptedLLM):
    """A provider double whose call raises a plain ``AssertionError``."""

    def chat(self, messages, system=None, progress_cb=None, json_mode=False) -> str:
        raise AssertionError("provider-side assertion")


def test_send_invariant_failure_is_its_own_error_type(world):
    ex, use = world
    use("allowed")
    llm = ScriptedLLM([_FINISH])
    ctx, state = _json_ctx(ex, llm), _state()
    _dispatch(ctx, state, "deploy", "c1")
    with pytest.raises(react_loop._SkillSendInvariantError):
        react_loop._request_turn(ctx, state, "sys", lambda _m: None)


def test_unrelated_assertion_error_keeps_the_llm_failure_path(world):
    ex, use = world
    use("allowed")
    llm = _AssertingLLM([_FINISH])
    ctx, state = _json_ctx(ex, llm), _state()
    turn = react_loop._request_turn(ctx, state, "sys", lambda _m: None)
    assert turn.early_return is not None
    assert turn.early_return.startswith("❌ LLM error")
