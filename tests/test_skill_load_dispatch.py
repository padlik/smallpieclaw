"""Phase-1 dispatch of the ``skill_load`` built-in (add-dedicated-skill-loading, group 1).

Dispatch resolves only an exact ``SkillRegistry`` name. It never consults the
path policy, never runs the file gate and never opens a file: an unknown ID is
refused at once, and a known ID is returned as a ``deferred`` outcome whose
lifecycle span stays open until the ReAct loop resolves it.
"""

from __future__ import annotations

import builtins
import os
from unittest.mock import MagicMock, patch

import pytest

import agent_logging
from builtin_tools.files import FileTools
from outcome_utils import read_execution
from skill_registry import SkillRegistry


def _write_skill(root, name: str) -> None:
    skill_dir = root / name
    skill_dir.mkdir()
    (skill_dir / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {name} skill\n---\n\nBody of {name}.\n",
        encoding="utf-8",
    )


@pytest.fixture
def registry(tmp_path) -> SkillRegistry:
    """A real registry over two skills, ``deploy`` and ``review``."""
    skills = tmp_path / "skills"
    skills.mkdir()
    _write_skill(skills, "deploy")
    _write_skill(skills, "review")
    return SkillRegistry(str(skills))


@pytest.fixture
def executor(make_builtin_executor, registry):
    """An executor with the registry wired and a spy path policy."""
    ex = make_builtin_executor(path_policy=MagicMock(name="path_policy"))
    ex.skill_registry = registry
    return ex


class _Observed:
    """Records file opens, gate calls and lifecycle events during one dispatch."""

    def __init__(self) -> None:
        self.opened: list[str] = []
        self.gate = MagicMock(wraps=FileTools._gate)
        self.events: list[agent_logging.LogEvent] = []


@pytest.fixture
def observed():
    obs = _Observed()
    real_open = builtins.open
    real_log_event = agent_logging.log_event

    def _open(file, *args, **kwargs):
        obs.opened.append(str(file))
        return real_open(file, *args, **kwargs)

    def _log_event(event, *args, **kwargs):
        obs.events.append(event)
        return real_log_event(event, *args, **kwargs)

    real_os_open = os.open

    def _os_open(file, *args, **kwargs):
        obs.opened.append(str(file))
        return real_os_open(file, *args, **kwargs)

    with patch.object(builtins, "open", _open), patch("os.open", _os_open), \
            patch.object(FileTools, "_gate", obs.gate), \
            patch.object(agent_logging, "log_event", _log_event):
        yield obs


def _skill_opens(obs: _Observed) -> list[str]:
    return [path for path in obs.opened if path.endswith("SKILL.md")]


@pytest.mark.parametrize("skill_id", ["Deploy", "", "deploy ", "ghost"])
def test_non_matching_id_is_refused(executor, observed, skill_id):
    result = executor.execute("skill_load", {"id": skill_id})
    assert result["success"] is False
    assert read_execution(result) == "refused"


def test_refusal_lists_available_ids(executor, observed):
    result = executor.execute("skill_load", {"id": "Deploy"})
    assert "Unknown skill id `Deploy`. Available: `deploy`, `review`." in result["error"]


@pytest.mark.parametrize("args", [{}, {"id": 42}, {"id": None}])
def test_non_string_id_is_refused_as_invalid_argument(executor, observed, args):
    result = executor.execute("skill_load", args)
    assert result["success"] is False
    assert read_execution(result) == "refused"
    assert "id" in result["error"]


@pytest.mark.parametrize("args", [{"id": "Deploy"}, {"id": 42}])
def test_refusal_performs_no_policy_gate_or_file_access(executor, observed, args):
    executor.execute("skill_load", args)
    assert executor.path_policy.method_calls == []
    observed.gate.assert_not_called()
    assert _skill_opens(observed) == []


def test_refusal_stages_no_pending_state(executor, observed):
    result = executor.execute("skill_load", {"id": "Deploy"})
    assert "token" not in result
    assert executor._pending == {}


def test_refusal_closes_its_span_at_dispatch(executor, observed):
    executor.execute("skill_load", {"id": "ghost"})
    assert observed.events == [agent_logging.LogEvent.TOOL_START, agent_logging.LogEvent.TOOL_FAILED]


def test_known_id_returns_deferred_disposition(executor, observed):
    result = executor.execute("skill_load", {"id": "deploy"})
    assert read_execution(result) == "deferred"
    assert result["skill_load_pending"] is True
    assert result["skill_id"] == "deploy"


def test_known_id_is_not_a_confirmation_request(executor, observed):
    result = executor.execute("skill_load", {"id": "deploy"})
    assert "requires_confirmation" not in result
    assert "token" not in result
    assert executor._pending == {}


def test_known_id_performs_no_policy_gate_or_file_access(executor, observed):
    executor.execute("skill_load", {"id": "deploy"})
    assert executor.path_policy.method_calls == []
    observed.gate.assert_not_called()
    assert _skill_opens(observed) == []


def test_known_id_defers_tool_end(executor, observed):
    executor.execute("skill_load", {"id": "deploy"})
    assert observed.events == [agent_logging.LogEvent.TOOL_START]


def test_known_id_stages_the_dispatch_call_context(executor, observed):
    seen: dict = {}

    def _capture() -> dict:
        seen.update(call_id=agent_logging.capture_call_context().get("call_id"))
        return seen

    real_dispatch = executor._dispatch

    def _dispatch(*args, **kwargs):
        _capture()
        return real_dispatch(*args, **kwargs)

    with patch.object(executor, "_dispatch", _dispatch):
        result = executor.execute("skill_load", {"id": "deploy"})
    assert seen["call_id"]
    assert result["skill_load_log_context"]["call_id"] == seen["call_id"]
    assert isinstance(result["skill_load_t0"], float)
