"""Skill prompt guidance points to ``skill_load`` (add-dedicated-skill-loading, group 10)."""

from __future__ import annotations

import pathlib

import pytest

import prompt_builder
from skill_registry import SkillRegistry

_ROOT = pathlib.Path(__file__).resolve().parent.parent
_ACTIVATION_SOURCES = [
    "prompts/system/04-execution.md",
    "prompts/sub-agent/02-task.md",
]
_TOOL_LISTS = ["prompts/system/03-capabilities.md", "prompts/sub-agent/03-tools.md"]


@pytest.fixture
def registry(tmp_path):
    (tmp_path / "deploy").mkdir()
    (tmp_path / "deploy" / "SKILL.md").write_text("---\nname: deploy\ndescription: Ship it.\n---\nbody\n")
    return SkillRegistry(str(tmp_path))


def test_skills_section_lists_id_and_description(registry):
    assert "  deploy — Ship it." in prompt_builder.format_skills(registry)


def test_skills_section_points_to_skill_load(registry):
    assert "Activate a skill with skill_load(id)." in prompt_builder.format_skills(registry)


def test_skills_section_has_no_file_read_activation(registry):
    section = prompt_builder.format_skills(registry)
    assert "file_read" not in section
    assert "SKILL.md" not in section


def test_empty_registry_yields_no_section(tmp_path):
    assert prompt_builder.format_skills(SkillRegistry(str(tmp_path))) == ""


@pytest.mark.parametrize("source", ["SYSTEM_PROMPT_TEMPLATE", *_ACTIVATION_SOURCES])
def test_prompt_never_instructs_file_read_activation(source):
    text = (
        getattr(prompt_builder, source) if source.isupper()
        else (_ROOT / source).read_text(encoding="utf-8")
    )
    assert "read its SKILL.md first using file_read" not in text
    assert "read its SKILL.md with file_read" not in text
    assert "skill_load" in text


@pytest.mark.parametrize("source", ["SYSTEM_PROMPT_TEMPLATE", *_TOOL_LISTS])
def test_built_in_tool_list_describes_skill_load(source):
    text = (
        getattr(prompt_builder, source) if source.isupper()
        else (_ROOT / source).read_text(encoding="utf-8")
    )
    assert "  skill_load " in text
