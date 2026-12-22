"""What actually reaches the provider for ``skill_load`` (group 7).

Native sends, JSON-mode sends and the native ``NotImplementedError`` fallback to
linearized history never carry a placeholder. An activation survives the
fallback, SHORT reuse works in JSON mode, and same-request retries resend the
resolved content unchanged without resolving or prompting again. The provider
and the operator prompt are the only substituted boundaries.
"""

from __future__ import annotations

import contextlib
import os
from unittest.mock import patch

import httpx
import pytest

import react_loop
from confirmation import ConfirmationManager, GrantLifetime
from interfaces import ChatResponse, ToolCall
from skill_registry import SkillRegistry
from tests.execution_harness import NativeScriptedLLM, RecordingExecutor, ScriptedLLM, build_context
from tests.test_file_tools_zone import _make_policy

PLACEHOLDER = react_loop._SKILL_LOAD_PLACEHOLDER
_LOAD = '{"action": "tool", "tool": "skill_load", "args": {"id": "deploy"}}'
_FINISH = '{"action": "finish", "result": "done"}'
SHORT_C1 = "Skill `deploy` is already active in this conversation (loaded by call `c1`)"


class _Operator:
    def __init__(self) -> None:
        self.requests: list[str] = []

    def request_confirmation(self, token, tool_name, description, progress) -> bool:
        self.requests.append(tool_name)
        return True


@pytest.fixture
def world(make_builtin_executor, tmp_path):
    """Executor with a real policy; ``use(tier)`` selects allowed or unrecognised skills."""
    tmp = str(tmp_path)
    policy = _make_policy(tmp)
    ex = make_builtin_executor(path_policy=policy)
    ex._coordinator = ConfirmationManager()
    roots = {"allowed": policy.skills_dir, "unrecognised": os.path.join(tmp, "ext_skills")}
    for root in roots.values():
        os.makedirs(os.path.join(root, "deploy"))
        with open(os.path.join(root, "deploy", "SKILL.md"), "w", encoding="utf-8") as stream:
            stream.write("---\nname: deploy\ndescription: d\n---\ndeploy instructions\n")

    def use(tier: str) -> str:
        ex.skill_registry = SkillRegistry(roots[tier])
        return os.path.dirname(os.path.realpath(ex.skill_registry.get("deploy").skill_md_path))

    return ex, use


def _tool_call(call_id: str) -> ChatResponse:
    return ChatResponse(tool_calls=[ToolCall(id=call_id, name="skill_load", arguments={"id": "deploy"})])


def _run(llm, ex, operator: _Operator | None = None):
    ctx = build_context(llm, RecordingExecutor(), builtin_executor=ex, confirmation=operator or _Operator())
    with patch("react_loop._build_system_prompt", return_value=("sys", None)):
        return react_loop.react_loop(ctx, "goal", progress_callback=lambda _m: None)


def _contents(messages) -> list[str]:
    return [str(m.get("content")) for m in messages]


def _no_placeholder(requests) -> bool:
    return not any(PLACEHOLDER in c for request in requests for c in _contents(request))


class _NativeThenJson(NativeScriptedLLM):
    """Native script, then scripted JSON replies after the local fallback."""

    def __init__(self, native: list, json_replies: list[str]) -> None:
        super().__init__(native)
        self._json_replies = list(json_replies)

    def chat(self, messages, system=None, progress_cb=None, json_mode=False) -> str:
        if not json_mode:
            return "• scripted compaction summary"
        self.json_mode_calls.append([dict(m) for m in messages])
        self._count_attempt("json")
        return self._json_replies.pop(0) if len(self._json_replies) > 1 else self._json_replies[0]


# ---------------------------------------------------------------------------
# 7.1
# ---------------------------------------------------------------------------

def test_native_sends_never_carry_a_placeholder(world):
    ex, use = world
    use("allowed")
    llm = NativeScriptedLLM([_tool_call("c1"), ChatResponse(text=_FINISH)])
    assert _run(llm, ex) == "done"
    assert len(llm.tool_calls_seen) == 2
    assert _no_placeholder(llm.tool_calls_seen)
    assert any("[skill deploy activated · c1]" in c for c in _contents(llm.tool_calls_seen[1]))


def test_native_send_keeps_one_valid_call_result_pair(world):
    ex, use = world
    use("allowed")
    llm = NativeScriptedLLM([_tool_call("c1"), ChatResponse(text=_FINISH)])
    _run(llm, ex)
    sent = llm.tool_calls_seen[1]
    react_loop.validate_native_history(sent)
    assert [m.get("tool_call_id") for m in sent if m["role"] == "tool"] == ["c1"]


def test_json_mode_sends_never_carry_a_placeholder(world):
    ex, use = world
    use("allowed")
    llm = ScriptedLLM([_LOAD, _FINISH])
    _run(llm, ex)
    requests = [call.messages for call in llm.calls]
    assert _no_placeholder(requests)
    assert any("[skill deploy activated · sk_" in c for c in _contents(requests[1]))


def test_native_fallback_to_linearized_history_never_carries_a_placeholder(world):
    ex, use = world
    use("allowed")
    llm = NativeScriptedLLM([_tool_call("c1"), NotImplementedError("native unsupported")])
    _run(llm, ex)
    assert len(llm.json_mode_calls) == 1
    assert _no_placeholder(llm.json_mode_calls)
    assert any("[skill deploy activated · c1]" in c for c in _contents(llm.json_mode_calls[0]))


def test_activation_survives_the_fallback_and_resolves_short(world):
    ex, use = world
    use("allowed")
    llm = _NativeThenJson([_tool_call("c1"), NotImplementedError("native unsupported")], [_LOAD, _FINISH])
    _run(llm, ex)
    assert len(llm.json_mode_calls) == 2
    assert _no_placeholder(llm.json_mode_calls)
    assert any(SHORT_C1 in c for c in _contents(llm.json_mode_calls[1]))


def test_short_reuse_works_in_json_mode(world):
    ex, use = world
    use("allowed")
    llm = ScriptedLLM([_LOAD, _LOAD, _FINISH])
    _run(llm, ex)
    third = _contents(llm.calls[2].messages)
    assert any("Skill `deploy` is already active in this conversation (loaded by call `sk_" in c for c in third)


# ---------------------------------------------------------------------------
# 7.2
# ---------------------------------------------------------------------------

class _FailOnceLLM(ScriptedLLM):
    """JSON provider double whose second request fails once with *failure* or returns empty."""

    def __init__(self, responses: list[str], failure: BaseException | None) -> None:
        super().__init__(responses)
        self._failure = failure
        self._failed = False

    def chat(self, messages, system=None, progress_cb=None, json_mode=False) -> str:
        if json_mode and len(self.calls) == 1 and not self._failed:
            self._failed = True
            self.calls.append(type(self.calls[0])(messages=list(messages), system=system, images_present=False))
            self._count_attempt("json")
            if self._failure is not None:
                raise self._failure
            return ""
        return super().chat(messages, system=system, progress_cb=progress_cb, json_mode=json_mode)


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
    opened: list[str] = []
    return opened, _patched_opens(opened)


@pytest.mark.parametrize("failure", [
    httpx.ConnectError("transient"),
    None,  # empty response
], ids=["transient_error", "empty_response"])
def test_retry_resends_identical_resolved_content(world, failure):
    ex, use = world
    use("allowed")
    llm = _FailOnceLLM([_LOAD, _FINISH], failure)
    _run(llm, ex)
    assert len(llm.calls) == 3
    assert _contents(llm.calls[1].messages) == _contents(llm.calls[2].messages)
    assert _no_placeholder([call.messages for call in llm.calls])


@pytest.mark.parametrize("failure", [httpx.ConnectError("transient"), None], ids=["transient_error", "empty_response"])
def test_retry_never_re_resolves(world, failure):
    ex, use = world
    use("allowed")
    llm = _FailOnceLLM([_LOAD, _FINISH], failure)
    opened, guard = _skill_opens()
    with guard:
        _run(llm, ex)
    assert len(opened) == 1


@pytest.mark.parametrize("failure", [httpx.ConnectError("transient"), None], ids=["transient_error", "empty_response"])
def test_retry_never_re_prompts(world, failure):
    ex, use = world
    use("unrecognised")
    operator = _Operator()
    llm = _FailOnceLLM([_LOAD, _FINISH], failure)
    _run(llm, ex, operator)
    assert operator.requests == ["skill_load"]


def test_granted_reuse_requests_no_confirmation_across_a_run(world):
    ex, use = world
    directory = use("unrecognised")
    ex._coordinator.add_grant("skill_load", directory, GrantLifetime.SESSION)
    operator = _Operator()
    _run(ScriptedLLM([_LOAD, _LOAD, _FINISH]), ex, operator)
    assert operator.requests == []
