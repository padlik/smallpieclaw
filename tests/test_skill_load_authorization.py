"""Full-load authorization for ``skill_load`` (add-dedicated-skill-loading, group 3).

``BuiltinExecutor.resolve_skill_load`` authorizes the realpath of the registered
SKILL.md for ``read`` exactly as ``file_read`` does (design D2): the real
``PathPolicy``, the real ``GrantLedger`` and the existing confirmation
lifecycle. The Telegram prompt is the only substituted boundary.
"""

from __future__ import annotations

import contextlib
import os
import threading
from unittest.mock import MagicMock, patch

import pytest

import react_loop
from confirmation import ConfirmationManager, GrantLifetime
from outcome_utils import effective_execution
from react_loop import ReactContext
from skill_registry import SkillRegistry
from tests.test_file_tools_zone import _make_policy

BODY = "Deploy instructions.\n"
# The FULL result carries the whole SKILL.md text, read in full (design D2).
FILE_TEXT = f"---\nname: deploy\ndescription: d\n---\n{BODY}"


def _skill_root(root, name: str = "deploy") -> str:
    """Create ``<root>/<name>/SKILL.md`` and return *root*."""
    skill_dir = os.path.join(root, name)
    os.makedirs(skill_dir, exist_ok=True)
    with open(os.path.join(skill_dir, "SKILL.md"), "w", encoding="utf-8") as stream:
        stream.write(f"---\nname: {name}\ndescription: d\n---\n{BODY}")
    return root


@pytest.fixture
def world(make_builtin_executor, tmp_path):
    """Executor with a real policy and coordinator; skills in three tiers."""
    tmp = str(tmp_path)
    prohibited = os.path.join(tmp, "forbidden")
    os.makedirs(prohibited)
    policy = _make_policy(tmp, prohibited_dirs=[prohibited])
    ex = make_builtin_executor(path_policy=policy)
    ex._coordinator = ConfirmationManager()
    roots = {
        "allowed": _skill_root(policy.skills_dir),
        "unrecognised": _skill_root(os.path.join(tmp, "ext_skills")),
        "prohibited": _skill_root(prohibited),
    }

    def use(tier: str) -> str:
        ex.skill_registry = SkillRegistry(roots[tier])
        return os.path.realpath(ex.skill_registry.get("deploy").skill_md_path)

    return ex, use


def _resolve(ex, **kwargs) -> dict:
    return ex.resolve_skill_load("deploy", "c1", **kwargs)


def _grant(ex, tool: str, real: str) -> None:
    ex._coordinator.add_grant(tool, os.path.dirname(real), GrantLifetime.SESSION)


@contextlib.contextmanager
def _no_skill_open():
    """Patch ``open`` and ``os.open`` so any SKILL.md open fails the test."""
    real_open, real_os_open = open, os.open

    def guarded(file, *args, **kwargs):
        assert not str(file).endswith("SKILL.md"), f"unexpected read of {file}"
        return real_open(file, *args, **kwargs)

    def guarded_os(file, *args, **kwargs):
        assert not str(file).endswith("SKILL.md"), f"unexpected read of {file}"
        return real_os_open(file, *args, **kwargs)

    with patch("builtins.open", guarded), patch("os.open", guarded_os):
        yield


def test_missing_policy_refuses_without_reading(world):
    ex, use = world
    use("allowed")
    ex.path_policy = None
    with _no_skill_open():
        result = _resolve(ex)
    assert effective_execution(result) == "refused"
    assert "Path policy not configured" in result["error"]


def test_prohibited_path_refuses_without_reading(world):
    ex, use = world
    use("prohibited")
    with _no_skill_open():
        result = _resolve(ex)
    assert effective_execution(result) == "refused"
    assert result["error"].startswith("Permission denied: prohibited path")


def test_allowed_path_reads_the_full_body_without_confirmation(world):
    ex, use = world
    use("allowed")
    result = _resolve(ex)
    assert result["success"] is True
    assert result["output"] == f"[skill deploy activated · c1]\n\n{FILE_TEXT}"
    assert ex._pending == {}


def test_full_body_is_read_without_a_size_window(world):
    ex, use = world
    real = use("allowed")
    large = "x" * 120_000
    with open(real, "w", encoding="utf-8") as stream:
        stream.write(f"---\nname: deploy\ndescription: d\n---\n{large}")
    assert _resolve(ex)["output"].endswith(large)


def test_full_load_marks_a_complete_activation(world):
    ex, use = world
    use("allowed")
    assert _resolve(ex)["skill_load_full"] is True


def test_unrecognised_path_proceeds_on_a_covering_skill_load_grant(world):
    ex, use = world
    _grant(ex, "skill_load", use("unrecognised"))
    result = _resolve(ex)
    assert result["success"] is True
    assert ex._pending == {}


def test_unrecognised_path_with_only_a_file_read_grant_requires_confirmation(world):
    ex, use = world
    _grant(ex, "file_read", use("unrecognised"))
    result = _resolve(ex)
    assert result.get("requires_confirmation") is True


def test_confirmation_stages_the_realpath_as_zone(world):
    ex, use = world
    real = use("unrecognised")
    result = _resolve(ex)
    assert ex._pending_confirmations.zone_path(result["token"]) == real


def test_confirmation_description_names_skill_and_directory(world):
    ex, use = world
    real = use("unrecognised")
    description = _resolve(ex)["description"]
    directory = os.path.dirname(real)
    assert description.startswith(f"Load skill `deploy` from `{directory}`")
    assert (
        f"📦 Scope: confirmation grants `{directory}` (all files under each) for this prompt; "
        "Till /reset grants them for the whole session." in description
    )


def test_confirmed_load_returns_the_full_body(world):
    ex, use = world
    use("unrecognised")
    token = _resolve(ex)["token"]
    result = ex.confirm(token)
    assert result["output"] == f"[skill deploy activated · c1]\n\n{FILE_TEXT}"
    assert result["skill_load_full"] is True


def test_scheduled_run_is_denied_without_grants_or_prompt(world):
    ex, use = world
    _grant(ex, "skill_load", use("unrecognised"))
    with patch.object(ex._coordinator.grant_ledger, "check", wraps=ex._coordinator.grant_ledger.check) as check:
        result = _resolve(ex, scheduled=True)
    check.assert_not_called()
    assert result["error_type"] == "scheduled_approval_denied"
    assert ex._pending == {}


def test_sub_agent_uses_the_headless_bridge(world):
    ex, use = world
    use("unrecognised")
    ex._subagent_confirm_prompt_fn = MagicMock()
    with patch.object(ex._coordinator, "request_headless_confirmation", return_value=True) as ask:
        result = _resolve(ex, caller_depth=1, caller_tag="sa-1")
    assert ask.call_args.args[1] == "skill_load"
    assert result["output"] == f"[skill deploy activated · c1]\n\n{FILE_TEXT}"


def test_sub_agent_denial_does_not_load(world):
    ex, use = world
    use("unrecognised")
    ex._subagent_confirm_prompt_fn = MagicMock()
    with patch.object(ex._coordinator, "request_headless_confirmation", return_value=False):
        result = _resolve(ex, caller_depth=1, caller_tag="sa-1")
    assert result["success"] is False
    assert "skill_load_full" not in result


@pytest.mark.parametrize("tier", ["allowed", "unrecognised", "prohibited"])
@pytest.mark.parametrize("granted", [False, True])
def test_authorization_equals_file_read_for_the_same_realpath(world, tier, granted):
    """With each tool holding its own grant (or none), the verdicts match."""
    ex, use = world
    real = use(tier)
    if granted:
        _grant(ex, "skill_load", real)
        _grant(ex, "file_read", real)
    skill = effective_execution(_resolve(ex))
    assert skill == effective_execution(ex.execute("file_read", {"path": real}))


# ---------------------------------------------------------------------------
# 3.2 Denial and timeout parity through the shared confirmation helper
# ---------------------------------------------------------------------------

def _ctx(ex, approved: bool) -> ReactContext:
    confirmation = MagicMock()
    confirmation.request_confirmation.return_value = approved
    return ReactContext(
        llm=MagicMock(), tool_index=MagicMock(), memory=MagicMock(),
        builtin_executor=ex, mcp_manager=None, skill_registry=ex.skill_registry,
        cancel_event=threading.Event(), confirmation=confirmation,
    )


@pytest.mark.parametrize("reason", ["denied", "timed out"])
def test_denial_matches_a_denied_file_read(world, reason):
    ex, use = world
    real = use("unrecognised")
    ctx = _ctx(ex, approved=False)
    skill = react_loop._await_tool_confirmation(ctx, _resolve(ex), "skill_load", {"id": "deploy"}, lambda _m: None)
    staged = ex.execute("file_read", {"path": real})
    file_read = react_loop._await_tool_confirmation(ctx, staged, "file_read", {"path": real}, lambda _m: None)
    assert skill == file_read
    assert skill["_operator_cancelled"] is True


def test_denial_records_no_activation(world):
    ex, use = world
    use("unrecognised")
    outcome = react_loop._await_tool_confirmation(
        _ctx(ex, approved=False), _resolve(ex), "skill_load", {"id": "deploy"}, lambda _m: None,
    )
    assert "skill_load_full" not in outcome
    assert ex._pending == {}


def test_approval_through_the_shared_helper_loads_the_body(world):
    ex, use = world
    use("unrecognised")
    outcome = react_loop._await_tool_confirmation(
        _ctx(ex, approved=True), _resolve(ex), "skill_load", {"id": "deploy"}, lambda _m: None,
    )
    assert outcome["skill_load_full"] is True


# ---------------------------------------------------------------------------
# Canonical-path binding: the read is bound to the path that was authorized
# ---------------------------------------------------------------------------

def _repoint_registry(ex, tmp_path) -> None:
    """Replace the registry with one whose ``deploy`` lives elsewhere (drift)."""
    other = _skill_root(str(tmp_path / "moved"))
    ex.skill_registry = SkillRegistry(other)


def test_confirmed_load_fails_closed_when_the_registered_path_drifts(world, tmp_path):
    ex, use = world
    use("unrecognised")
    token = _resolve(ex)["token"]
    _repoint_registry(ex, tmp_path)
    with _no_skill_open():
        result = ex.confirm(token)
    assert result["success"] is False
    assert "skill_load_full" not in result


def test_immediate_load_fails_closed_when_the_file_changes_after_the_check(world):
    ex, use = world
    real = use("allowed")
    real_gate = ex._files._gate

    def gate_then_replace(*args, **kwargs):
        verdict = real_gate(*args, **kwargs)
        replacement = real + ".new"
        with open(replacement, "w", encoding="utf-8") as stream:
            stream.write(FILE_TEXT)
        os.replace(replacement, real)  # same path, different file than was checked
        return verdict

    with patch.object(ex._files, "_gate", gate_then_replace):
        result = _resolve(ex)
    assert result["success"] is False
    assert "skill_load_full" not in result


def test_confirmed_load_fails_closed_when_the_file_changes_before_approval(world):
    ex, use = world
    real = use("unrecognised")
    token = _resolve(ex)["token"]
    replacement = real + ".new"
    with open(replacement, "w", encoding="utf-8") as stream:
        stream.write(FILE_TEXT)
    os.replace(replacement, real)
    result = ex.confirm(token)
    assert result["success"] is False
    assert "skill_load_full" not in result


def test_run_without_a_checked_path_fails_closed(world):
    ex, use = world
    use("allowed")
    with _no_skill_open():
        result = ex._run("skill_load", {"id": "deploy", "call_id": "c1"})
    assert result["success"] is False
    assert "skill_load_full" not in result


def test_staged_confirmation_binds_the_checked_path(world):
    ex, use = world
    real = use("unrecognised")
    token = _resolve(ex)["token"]
    assert ex._pending[token][1]["_checked_path"] == real
