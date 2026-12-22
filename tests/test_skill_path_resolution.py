"""Tests for skill path resolution in builtin_tools/files.py.

Covers _expand_skill_paths (unit) and _run_file_read SKILL.md intercept (integration).
"""

from __future__ import annotations

import logging
import os
import tempfile
from unittest.mock import MagicMock

from builtin_tools.files import FileTools, _expand_skill_paths
from path_policy import PathPolicy
from skill_registry import Skill


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_policy(skill_dir: str) -> PathPolicy:
    """Create a PathPolicy that allows reads under *skill_dir*."""
    workspace = os.path.realpath(skill_dir)
    downloads = workspace
    # Agent-internal (prohibited) dirs must live OUTSIDE the Tier 1 workspace —
    # the Tier 1 conflict check fails policy construction on any overlap
    # between a tier-1 dir and a prohibited path.
    agent_root = os.path.realpath(
        os.path.join(workspace, "..", f"agent-internal-{os.path.basename(workspace)}")
    )
    data_home = os.path.join(agent_root, "xdg", "data", "test-agent")
    state_home = os.path.join(agent_root, "xdg", "state", "test-agent")
    config_home = os.path.join(agent_root, "xdg", "config", "test-agent")
    vault = os.path.join(agent_root, "vault.toml")
    config = os.path.join(config_home, "config.toml")
    results = os.path.join(workspace, "results")
    for d in (workspace, data_home, state_home, config_home, results):
        os.makedirs(d, exist_ok=True)
    with open(vault, "w") as f:
        f.write("[secrets]\n")
    with open(config, "w") as f:
        f.write("\n")
    return PathPolicy.create(
        agent_name="test-agent",
        workspace_dir=workspace,
        downloads_dir=downloads,
        tmp_dir="/tmp/test-agent",
        skills_dir=workspace,
        results_dir=results,
        data_home=data_home,
        state_home=state_home,
        config_home=config_home,
        vault_path=vault,
        config_path=config,
        logger=logging.getLogger("test"),
    )


def _make_ft_with_registry(skill_dir: str, skill_md_path: str) -> FileTools:
    skill = Skill(name="test-skill", description="test", path=skill_dir, skill_md_path=skill_md_path)
    registry = MagicMock()
    registry.all.return_value = [skill]
    owner = MagicMock()
    owner.skill_registry = registry
    owner.path_policy = _make_policy(skill_dir)
    owner._scope_owner_from_caller_tag = lambda _d, _t: None
    return FileTools(owner)


def _make_ft_registry_none() -> FileTools:
    owner = MagicMock()
    owner.skill_registry = None
    owner.path_policy = None
    owner._scope_owner_from_caller_tag = lambda _d, _t: None
    return FileTools(owner)


def _make_ft_skill_not_found() -> FileTools:
    registry = MagicMock()
    registry.all.return_value = []
    owner = MagicMock()
    owner.skill_registry = registry
    owner.path_policy = None
    owner._scope_owner_from_caller_tag = lambda _d, _t: None
    return FileTools(owner)


# ---------------------------------------------------------------------------
# Unit: _expand_skill_paths
# ---------------------------------------------------------------------------

class TestExpandSkillPaths:

    def test_tier1_dot_slash_replaced_globally(self):
        content = "Run ./scripts/run.sh and load ./assets/.env"
        result = _expand_skill_paths(content, "/skill")
        assert "/skill/scripts/run.sh" in result
        assert "/skill/assets/.env" in result
        assert "./" not in result

    def test_tier1_absolute_paths_unchanged(self):
        content = "Use /usr/bin/python3"
        assert _expand_skill_paths(content, "/skill") == content

    def test_tier2_scripts_in_code_fence(self):
        content = "```\nscripts/run.sh\n```"
        result = _expand_skill_paths(content, "/skill")
        assert "/skill/scripts/run.sh" in result

    def test_tier2_assets_in_inline_span(self):
        content = "Load `assets/.env` before running."
        result = _expand_skill_paths(content, "/skill")
        assert "`/skill/assets/.env`" in result

    def test_tier2_compound_name_not_matched(self):
        content = "See `static-assets/style.css`"
        result = _expand_skill_paths(content, "/skill")
        assert "static-assets/style.css" in result
        assert "static-/skill/assets" not in result

    def test_tier2_not_applied_in_prose(self):
        content = "The scripts/ directory contains helpers."
        result = _expand_skill_paths(content, "/skill")
        assert "The scripts/ directory" in result

    def test_tier2_all_four_standard_subdirs_in_code_fence(self):
        content = "```\nscripts/a.sh\nassets/b.txt\nreferences/c.md\ntests/d.py\n```"
        result = _expand_skill_paths(content, "/skill")
        assert "/skill/scripts/a.sh" in result
        assert "/skill/assets/b.txt" in result
        assert "/skill/references/c.md" in result
        assert "/skill/tests/d.py" in result

    def test_tier1_parent_dir_reference_not_mangled(self):
        content = "Run cd ../parent && ls"
        result = _expand_skill_paths(content, "/skill")
        assert "../parent" in result
        assert "/skill/parent" not in result

    def test_skill_dir_with_backslash_does_not_crash(self):
        """A skill_dir containing a backslash must not be treated as a re.sub
        backreference (e.g. \\1) in the replacement string."""
        content = "Run ./scripts/run.sh"
        result = _expand_skill_paths(content, r"/skills/foo\Users")
        assert r"/skills/foo\Users/scripts/run.sh" in result

    def test_tier2_fence_with_attributes_in_info_string(self):
        content = "```python {.line-numbers}\nscripts/run.sh\n```"
        result = _expand_skill_paths(content, "/skill")
        assert "/skill/scripts/run.sh" in result


# ---------------------------------------------------------------------------
# Integration: _run_file_read SKILL.md intercept
# ---------------------------------------------------------------------------

class TestRunFileReadSkillMdIntercept:

    def test_tier1_substitution_applied(self):
        with tempfile.TemporaryDirectory() as skill_dir:
            skill_md = os.path.join(skill_dir, "SKILL.md")
            with open(skill_md, "w") as f:
                f.write("Run ./scripts/fetch.py")
            ft = _make_ft_with_registry(skill_dir, skill_md)
            result = ft._run_file_read({"_resolved_path": skill_md})
            assert result["success"] is True
            assert f"{skill_dir}/scripts/fetch.py" in result["output"]
            assert "./" not in result["output"]

    def test_registry_none_fallback_uses_dirname(self):
        """Case (a): registry not yet wired → dirname used, substitution still runs."""
        with tempfile.TemporaryDirectory() as skill_dir:
            skill_md = os.path.join(skill_dir, "SKILL.md")
            with open(skill_md, "w") as f:
                f.write("Run ./scripts/helper.sh")
            ft = _make_ft_registry_none()
            result = ft._run_file_read({"_resolved_path": skill_md})
            assert f"{skill_dir}/scripts/helper.sh" in result["output"]

    def test_non_registered_skill_md_skips_substitution(self):
        """Case (b): registry set but skill not found → raw content returned."""
        with tempfile.TemporaryDirectory() as tmp:
            skill_md = os.path.join(tmp, "SKILL.md")
            with open(skill_md, "w") as f:
                f.write("Run ./scripts/fetch.py")
            ft = _make_ft_skill_not_found()
            result = ft._run_file_read({"_resolved_path": skill_md})
            assert "./scripts/fetch.py" in result["output"]
            assert f"{tmp}/scripts/fetch.py" not in result["output"]

    def test_non_skill_md_file_not_substituted(self):
        """Non-SKILL.md files are passed through unchanged."""
        with tempfile.TemporaryDirectory() as skill_dir:
            readme = os.path.join(skill_dir, "README.md")
            with open(readme, "w") as f:
                f.write("See ./scripts/run.sh for details")
            skill_md = os.path.join(skill_dir, "SKILL.md")
            ft = _make_ft_with_registry(skill_dir, skill_md)
            result = ft._run_file_read({"_resolved_path": readme})
            assert "./scripts/run.sh" in result["output"]

    def test_exec_file_read_through_symlinked_dir(self):
        """End-to-end via _exec_file_read (the real production entrypoint): the
        registry stores realpath'd paths, and _exec_file_read realpaths the
        incoming path too, so a symlinked skills_dir must still match and get
        substitution applied — instead of silently falling into the
        'skill not found' branch (see skill_registry.py Skill.path/skill_md_path).
        """
        with tempfile.TemporaryDirectory() as real_dir:
            skill_dir = os.path.join(real_dir, "actual-skill")
            os.makedirs(skill_dir)
            skill_md = os.path.join(skill_dir, "SKILL.md")
            with open(skill_md, "w") as f:
                f.write("Run ./scripts/fetch.py")

            link_dir = os.path.join(real_dir, "linked-skill")
            os.symlink(skill_dir, link_dir)
            linked_skill_md = os.path.join(link_dir, "SKILL.md")

            # Mirrors skill_registry.py's realpath-based construction.
            ft = _make_ft_with_registry(
                os.path.realpath(skill_dir), os.path.realpath(skill_md)
            )
            result = ft._exec_file_read({"path": linked_skill_md})
            assert result["success"] is True
            assert f"{os.path.realpath(skill_dir)}/scripts/fetch.py" in result["output"]
            assert "./" not in result["output"]


# ---------------------------------------------------------------------------
# skill_load full-load output (add-dedicated-skill-loading, group 4)
# ---------------------------------------------------------------------------

_SKILL_TEXT = (
    "---\nname: deploy\ndescription: d\n---\n"
    "Run ./scripts/fetch.py first.\n"
    "See the scripts/ folder in prose.\n"
    "```\npython scripts/run.py\n```\n"
)


class TestSkillLoadSubstitution:
    """skill_load output is path-substituted, rooted at the registry ``Skill.path``."""

    @staticmethod
    def _executor(make_builtin_executor, skills_root: str):
        from skill_registry import SkillRegistry

        ex = make_builtin_executor(path_policy=_make_policy(skills_root))
        ex.skill_registry = SkillRegistry(skills_root)
        return ex

    @staticmethod
    def _write(skills_root: str) -> None:
        os.makedirs(os.path.join(skills_root, "deploy"))
        with open(os.path.join(skills_root, "deploy", "SKILL.md"), "w") as f:
            f.write(_SKILL_TEXT)

    def test_tier1_reference_is_rooted_at_skill_path(self, make_builtin_executor, tmp_path):
        root = str(tmp_path / "skills")
        self._write(root)
        ex = self._executor(make_builtin_executor, root)
        skill_dir = ex.skill_registry.get("deploy").path
        output = ex.resolve_skill_load("deploy", "c1")["output"]
        assert f"Run {skill_dir}/scripts/fetch.py first." in output

    def test_tier2_reference_in_code_is_rooted_at_skill_path(self, make_builtin_executor, tmp_path):
        root = str(tmp_path / "skills")
        self._write(root)
        ex = self._executor(make_builtin_executor, root)
        skill_dir = ex.skill_registry.get("deploy").path
        output = ex.resolve_skill_load("deploy", "c1")["output"]
        assert f"python {skill_dir}/scripts/run.py" in output

    def test_prose_is_left_unchanged(self, make_builtin_executor, tmp_path):
        root = str(tmp_path / "skills")
        self._write(root)
        ex = self._executor(make_builtin_executor, root)
        output = ex.resolve_skill_load("deploy", "c1")["output"]
        assert "See the scripts/ folder in prose." in output

    def test_symlinked_registry_directory_roots_at_skill_path(self, make_builtin_executor, tmp_path):
        real_root = str(tmp_path / "real_skills")
        self._write(real_root)
        link_root = str(tmp_path / "skills")
        os.symlink(real_root, link_root)
        ex = self._executor(make_builtin_executor, link_root)
        skill_dir = ex.skill_registry.get("deploy").path
        output = ex.resolve_skill_load("deploy", "c1")["output"]
        assert f"Run {skill_dir}/scripts/fetch.py first." in output
        assert "./scripts" not in output

    def test_file_read_of_skill_md_is_not_an_activation(self, make_builtin_executor, tmp_path):
        root = str(tmp_path / "skills")
        self._write(root)
        ex = self._executor(make_builtin_executor, root)
        md = ex.skill_registry.get("deploy").skill_md_path
        result = ex.execute("file_read", {"path": md})
        assert "skill_load_full" not in result
        assert not result["output"].startswith("[skill ")
