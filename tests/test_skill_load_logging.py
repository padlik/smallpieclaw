"""One lifecycle span per ``skill_load`` call (add-dedicated-skill-loading, group 9).

TOOL_START is emitted at dispatch; the span closes exactly once, carrying the
dispatch ``call_id``/``step``: TOOL_END for SHORT or FULL, a cancelled TOOL_END
for denial, run cancellation or operator stop, and TOOL_FAILED for any other
incomplete exit. ``agent_logging.log_event`` is observed, never replaced.
"""

from __future__ import annotations

import os
from unittest.mock import patch

import httpx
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

_FINISH = '{"action": "finish", "result": "done"}'
_LOAD = '{"action": "tool", "tool": "skill_load", "args": {"id": "deploy"}}'
_CLOSE = (agent_logging.LogEvent.TOOL_END, agent_logging.LogEvent.TOOL_FAILED)


class _Operator:
    def __init__(self, approve: bool = True, on_request=None) -> None:
        self.approve, self.on_request = approve, on_request

    def request_confirmation(self, token, tool_name, description, progress) -> bool:
        if self.on_request:
            self.on_request()
        return self.approve


@pytest.fixture
def world(make_builtin_executor, tmp_path):
    tmp = str(tmp_path)
    policy = _make_policy(tmp)
    ex = make_builtin_executor(path_policy=policy)
    ex._coordinator = ConfirmationManager()
    roots = {"allowed": policy.skills_dir, "unrecognised": os.path.join(tmp, "ext")}
    for root in roots.values():
        os.makedirs(os.path.join(root, "deploy"))
        with open(os.path.join(root, "deploy", "SKILL.md"), "w") as f:
            f.write("---\nname: deploy\ndescription: d\n---\nbody\n")

    def use(tier: str) -> None:
        ex.skill_registry = SkillRegistry(roots[tier])

    return ex, use


@pytest.fixture
def events():
    """Record (event, fields, bound call_id, bound step) for skill_load records."""
    seen: list[tuple] = []
    real = agent_logging.log_event

    def spy(event, *args, **kwargs):
        if kwargs.get("tool") == "skill_load":
            bound = structlog.contextvars.get_contextvars()
            seen.append((event, kwargs, bound.get("call_id"), bound.get("step")))
        return real(event, *args, **kwargs)

    with patch.object(agent_logging, "log_event", spy):
        yield seen


def _ctx(ex, llm=None, operator=None, **kw):
    return build_context(llm or ScriptedLLM([_FINISH]), RecordingExecutor(), builtin_executor=ex,
                         confirmation=operator or _Operator(), **kw)


def _state():
    return _LoopState(messages=[{"role": "user", "content": "goal"}], goal_idx=0, max_steps=8)


def _dispatch(ctx, state, call_id):
    agent_logging.bind_step(state.step)
    tc = ToolCall(id=call_id, name="skill_load", arguments={"id": "deploy"})
    action = {"action": "tool", "tool": "skill_load", "args": {"id": "deploy"}}
    _dispatch_action(ctx, action, _result_sink(state, tc), state, "goal", 0.0, lambda _m: None)


def _resolve(ctx, state):
    agent_logging.bind_step(state.step + 1)
    early = react_loop._resolve_skill_loads_pre(ctx, state, lambda _m: None)
    return early or react_loop._resolve_skill_loads_post(ctx, state, lambda _m: None)


def _spans(events):
    """Map dispatch call_id -> list of closing records for that call."""
    starts = [e[2] for e in events if e[0] == agent_logging.LogEvent.TOOL_START]
    return {cid: [e for e in events if e[0] in _CLOSE and e[2] == cid] for cid in starts}, events


def _only_close(events):
    spans, _ = _spans(events)
    [(cid, closes)] = spans.items()
    [close] = closes
    return cid, close


def test_full_load_closes_once_with_tool_end_and_dispatch_identity(world, events):
    ex, use = world
    use("allowed")
    ctx, state = _ctx(ex), _state()
    state.step = 3
    _dispatch(ctx, state, "c1")
    start_step = events[0][3]
    _resolve(ctx, state)
    _cid, close = _only_close(events)
    assert close[0] == agent_logging.LogEvent.TOOL_END
    assert close[3] == start_step == 3
    assert state.tool_calls == 1


def test_short_load_closes_once_with_tool_end(world, events):
    ex, use = world
    use("allowed")
    ctx, state = _ctx(ex), _state()
    _dispatch(ctx, state, "c1")
    _resolve(ctx, state)
    events.clear()
    state.step = 3
    _dispatch(ctx, state, "c2")
    _resolve(ctx, state)
    _cid, close = _only_close(events)
    assert close[0] == agent_logging.LogEvent.TOOL_END and close[3] == 3
    assert state.tool_calls == 2


def test_confirmed_full_load_closes_once(world, events):
    ex, use = world
    use("unrecognised")
    ctx, state = _ctx(ex, operator=_Operator(approve=True)), _state()
    _dispatch(ctx, state, "c1")
    _resolve(ctx, state)
    _cid, close = _only_close(events)
    assert close[0] == agent_logging.LogEvent.TOOL_END
    assert not close[1].get("cancelled")


def test_headless_approved_full_load_closes_once(world, events):
    ex, use = world
    use("unrecognised")
    ex._subagent_confirm_prompt_fn = lambda *a: None
    ctx, state = _ctx(ex, depth=1, label="sa-1"), _state()
    with patch.object(ex._coordinator, "request_headless_confirmation", return_value=True):
        _dispatch(ctx, state, "c1")
        _resolve(ctx, state)
    _cid, close = _only_close(events)
    assert close[0] == agent_logging.LogEvent.TOOL_END


def test_denial_closes_with_a_cancelled_tool_end(world, events):
    ex, use = world
    use("unrecognised")
    ctx, state = _ctx(ex, operator=_Operator(approve=False)), _state()
    _dispatch(ctx, state, "c1")
    _resolve(ctx, state)
    _cid, close = _only_close(events)
    assert close[0] == agent_logging.LogEvent.TOOL_END
    assert close[1]["cancelled"] is True and close[1]["exit_code"] == -1
    assert isinstance(close[1]["dur_ms"], int)


def test_later_entry_after_denial_closes_cancelled(world, events):
    ex, use = world
    use("unrecognised")
    ctx, state = _ctx(ex, operator=_Operator(approve=False)), _state()
    _dispatch(ctx, state, "c1")
    _dispatch(ctx, state, "c2")
    with patch("react_loop._build_system_prompt", return_value=("sys", None)):
        react_loop.react_loop(ctx, "goal", progress_callback=lambda _m: None, initial_state=state)
    spans, _ = _spans(events)
    assert all(len(closes) == 1 for closes in spans.values()) and len(spans) == 2
    assert all(c[0][0] == agent_logging.LogEvent.TOOL_END and c[0][1]["cancelled"] for c in spans.values())


def test_run_cancellation_closes_with_a_cancelled_tool_end(world, events):
    ex, use = world
    use("allowed")
    ctx = _ctx(ex, ScriptedLLM([_LOAD, _FINISH]))

    def progress(msg):
        if "Running tool: `skill_load`" in msg:
            ctx.cancel_event.set()

    with patch("react_loop._build_system_prompt", return_value=("sys", None)):
        react_loop.react_loop(ctx, "goal", progress_callback=progress)
    _cid, close = _only_close(events)
    assert close[0] == agent_logging.LogEvent.TOOL_END
    assert close[1]["cancelled"] is True and close[1]["exit_code"] == -1
    assert all(e[0] != agent_logging.LogEvent.TOOL_FAILED for e in events)


def test_incomplete_exit_closes_with_tool_failed(world, events):
    ex, use = world
    use("allowed")
    ctx, state = _ctx(ex), _state()
    _dispatch(ctx, state, "c1")
    _resolve(ctx, state)
    _dispatch(ctx, state, "c2")  # SHORT candidate kept past stage A
    events.clear()
    state.step = 1
    with patch.object(react_loop, "_prepare_request", side_effect=httpx.ConnectError("down")):
        react_loop._run_single_step(ctx, state, "sys", "goal", 0.0, lambda _m: None, False)
    closes = [e for e in events if e[0] in _CLOSE]
    [close] = closes
    assert close[0] == agent_logging.LogEvent.TOOL_FAILED
    fields = close[1]
    assert isinstance(fields["dur_ms"], int) and fields["exit_code"] == -1
    assert fields["error_type"] and fields["err"]


# ---------------------------------------------------------------------------
# Reconciliation: depth >= 1 denial/timeout through the headless bridge
# ---------------------------------------------------------------------------

def _headless(ex, events, approved, **bridge):
    ex._subagent_confirm_prompt_fn = bridge.get("prompt_fn", lambda *a: None)
    ctx, state = _ctx(ex, depth=1, label="sa-1"), _state()
    with patch.object(ex._coordinator, "request_headless_confirmation", return_value=approved):
        _dispatch(ctx, state, "c1")
        result = _resolve(ctx, state)
    return state, result


def test_headless_denial_closes_with_a_cancelled_tool_end(world, events):
    ex, use = world
    use("unrecognised")
    _headless(ex, events, approved=False)
    _cid, close = _only_close(events)
    assert close[0] == agent_logging.LogEvent.TOOL_END
    assert close[1]["cancelled"] is True and close[1]["exit_code"] == -1


def test_headless_denial_keeps_the_existing_result_and_run_control(world, events):
    ex, use = world
    use("unrecognised")
    state, result = _headless(ex, events, approved=False)
    content = state.messages[-1]["content"]
    assert "Sub-agent sensitive operation denied or timed out ('skill_load'" in content
    assert "_skill_load_denied" not in content
    assert result is None and state.operator_cancelled is False
    assert state.skill_activations == {}


def test_missing_bridge_refusal_still_closes_with_tool_failed(world, events):
    ex, use = world
    use("unrecognised")
    ex._subagent_confirm_prompt_fn = None
    ctx, state = _ctx(ex, depth=1, label="sa-1"), _state()
    _dispatch(ctx, state, "c1")
    _resolve(ctx, state)
    _cid, close = _only_close(events)
    assert close[0] == agent_logging.LogEvent.TOOL_FAILED


def test_scheduled_denial_still_closes_with_tool_failed(world, events):
    from builtin_executor import ScheduledToolDispatch

    ex, use = world
    use("unrecognised")
    ctx, state = _ctx(ScheduledToolDispatch(ex)), _state()
    _dispatch(ctx, state, "c1")
    _resolve(ctx, state)
    _cid, close = _only_close(events)
    assert close[0] == agent_logging.LogEvent.TOOL_FAILED


def test_policy_refusal_still_closes_with_tool_failed(world, events):
    ex, use = world
    use("allowed")
    ctx, state = _ctx(ex, depth=1, label="sa-1"), _state()
    _dispatch(ctx, state, "c1")
    ex.path_policy = None
    _resolve(ctx, state)
    _cid, close = _only_close(events)
    assert close[0] == agent_logging.LogEvent.TOOL_FAILED


def test_file_read_headless_denial_result_is_unchanged(world):
    ex, use = world
    ex._subagent_confirm_prompt_fn = lambda *a: None
    with patch.object(ex._coordinator, "request_headless_confirmation", return_value=False):
        result = ex._headless_confirm_bridge("file_read", {"path": "/x"}, "d", caller_tag="sa-1")
    assert set(result) == {"success", "output", "error", "exit_code", "_execution_disposition"}
