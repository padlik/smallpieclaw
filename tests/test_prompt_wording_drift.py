"""Wording-drift guards for the rendered system / sub-agent prompts.

These tests pin model-facing prompt text to the live tool behaviour verified in
source (descriptors, executor handlers, logging, react loop). They render the
real ``prompts/`` templates, the legacy ``SYSTEM_PROMPT_TEMPLATE`` fallback, and
the real ``format_log_section`` output.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

from prompt_builder import build_system_prompt as legacy_build_system_prompt
from prompt_builder import format_log_section
from prompt_loader import build_system_prompt
from tests.test_prompt_loader import _RUNTIME_PROMPTS_DIR, _render_runtime_prompt

_GEN_KNOBS = ("max_tokens", "temperature", "top_p")


def _tool_line(prompt: str, name: str) -> str:
    """Return the first built-in tool entry line for *name*."""
    return next(
        line for line in prompt.splitlines()
        if line.strip().startswith(name + " ") and "\u2014" in line
    )


def _render_legacy() -> str:
    """Render the legacy SYSTEM_PROMPT_TEMPLATE fallback."""
    tool_index = MagicMock()
    tool_index.search.return_value = []
    memory = MagicMock()
    memory.as_prompt_text.return_value = "No memory."
    llm = MagicMock()
    llm._models = []
    llm.llm_cfg = {}
    with patch("prompt_builder.format_tools", return_value="No tools."), \
         patch("prompt_builder.format_models", return_value=""):
        prompt, _ = legacy_build_system_prompt(
            tool_index=tool_index, memory=memory, results=None, skill_registry=None,
            llm=llm, tmp_dir="/tmp/agent", downloads_dir="downloads",
            log_file="agent.log", log_backup_count=30, top_tools=3,
        )
    return prompt


def _render_sub_agent_with_parent() -> str:
    """Render the sub-agent variant with a parent context section."""
    tool_index = MagicMock()
    tool_index.search.return_value = []
    memory = MagicMock()
    memory.as_prompt_text.return_value = "No memory."
    llm = MagicMock()
    llm._models = []
    llm.llm_cfg = {}
    with patch("prompt_builder.format_tools", return_value="No tools."), \
         patch("prompt_builder.format_skills", return_value=""), \
         patch("prompt_builder.format_models", return_value=""), \
         patch("prompt_builder.format_log_section", return_value="Log section."):
        prompt, _ = build_system_prompt(
            tool_index=tool_index, memory=memory, results=None, skill_registry=None,
            llm=llm, tmp_dir="/tmp/agent", downloads_dir="downloads",
            log_file="agent.log", log_backup_count=30, top_tools=3,
            user_goal="do it", prompts_dir=_RUNTIME_PROMPTS_DIR, mode="sub-agent",
            parent_context_section="PARENT CONTEXT (injected by parent agent):\n  k: v",
        )
    return prompt


class TestSystemTemplate:
    """prompts/system/* (main agent, on-demand and scheduled children)."""

    def test_spawn_agent_advertises_model_not_generation_knobs(self) -> None:
        line = _tool_line(_render_runtime_prompt("default"), "spawn_agent")
        assert "model" in line and "canonical" in line
        assert [k for k in _GEN_KNOBS if k in line] == []

    def test_schedule_lists_current_actions_and_main_only_mutation(self) -> None:
        line = _tool_line(_render_runtime_prompt("default"), "schedule")
        for action in ("list", "show", "add", "modify", "remove", "pause", "resume", "run_now"):
            assert action in line
        assert "main agent only" in line

    def test_file_patch_describes_nth_occurrence_not_ambiguity_error(self) -> None:
        line = _tool_line(_render_runtime_prompt("default"), "file_patch")
        assert "or is ambiguous" not in line
        assert "Nth" in line

    def test_secret_get_distinguishes_values_and_secrets(self) -> None:
        prompt = _render_runtime_prompt("default")
        assert "[values]" in _tool_line(prompt, "secret_get")
        assert "[values]" in prompt.split("VAULT RULES:")[1]

    def test_lists_agent_coordination_tools(self) -> None:
        prompt = _render_runtime_prompt("default")
        _tool_line(prompt, "wait_for_any_agent")
        _tool_line(prompt, "cancel_agent")

    def test_no_platform_assumption(self) -> None:
        assert "Raspberry Pi" not in _render_runtime_prompt("default")

    def test_sub_agent_isolation_is_conversation_not_memory_or_files(self) -> None:
        prompt = _render_runtime_prompt("default")
        assert "NO access to your memory" not in prompt
        assert "conversation history" in prompt

    def test_role_dependent_capabilities_noted(self) -> None:
        prompt = _render_runtime_prompt("default")
        assert "cannot spawn" in prompt

    def test_response_format_mentions_native_tool_calling(self) -> None:
        prompt = _render_runtime_prompt("default")
        assert "native tool call" in prompt.split("RESPONSE FORMAT")[1]


class TestSubAgentTemplate:
    """prompts/sub-agent/* (plan-step children)."""

    def test_parent_context_heading_rendered_once(self) -> None:
        assert _render_sub_agent_with_parent().count("PARENT CONTEXT") == 1

    def test_identity_does_not_claim_memory_and_file_isolation(self) -> None:
        prompt = _render_runtime_prompt("sub-agent")
        assert "NO access to the parent agent's memory" not in prompt
        assert "plan step" in prompt

    def test_large_output_location_is_results_dir(self) -> None:
        prompt = _render_runtime_prompt("sub-agent")
        assert "session_logs folder" not in prompt
        assert "results" in prompt.split("Large shell outputs")[1].split("\n\n")[0]

    def test_secret_get_values_and_headless_confirmation(self) -> None:
        prompt = _render_runtime_prompt("sub-agent")
        line = _tool_line(prompt, "secret_get")
        assert "[values]" in line
        assert "Telegram" in line

    def test_file_patch_no_ambiguity_claim(self) -> None:
        line = _tool_line(_render_runtime_prompt("sub-agent"), "file_patch")
        assert "occurrence" in line


class TestLogSection:
    """format_log_section — SQLite store primary, prose log as fallback."""

    def test_points_at_log_query_and_detail_first(self) -> None:
        text = format_log_section("agent.log", 30)
        assert text.index("log_query") < text.index("file_read")
        assert "log_detail" in text

    def test_describes_dated_gzip_rotation(self) -> None:
        text = format_log_section("agent.log", 30)
        assert ".gz" in text
        assert "← yesterday" not in text


class TestLegacyTemplate:
    """prompt_builder.SYSTEM_PROMPT_TEMPLATE deprecated fallback copy."""

    def test_secret_get_values_and_file_patch_wording(self) -> None:
        prompt = _render_legacy()
        assert "[values]" in _tool_line(prompt, "secret_get")
        assert "or is ambiguous" not in _tool_line(prompt, "file_patch")
        assert "Raspberry Pi" not in prompt
        assert "NO access to your memory" not in prompt


class TestToolDescriptions:
    """Model-facing descriptor/schema description text (not schema shape)."""

    def test_file_patch_descriptions_match_handler(self) -> None:
        from builtin_tools.descriptors import BUILTIN_TOOLS
        from builtin_tools.schemas import BUILTIN_TOOL_SCHEMAS

        desc = BUILTIN_TOOLS["file_patch"].description
        assert "matches more than one" not in desc
        assert "Always requires operator confirmation" not in desc
        assert BUILTIN_TOOL_SCHEMAS["file_patch"]["description"].endswith(
            "outside the trusted zones."
        )

    def test_secret_get_descriptions_mention_values(self) -> None:
        from builtin_tools.descriptors import BUILTIN_TOOLS
        from builtin_tools.schemas import BUILTIN_TOOL_SCHEMAS

        assert "[values]" in BUILTIN_TOOLS["secret_get"].description
        assert "[values]" in BUILTIN_TOOL_SCHEMAS["secret_get"]["description"]

    def test_spawn_agent_description_not_complete_isolation(self) -> None:
        from builtin_tools.descriptors import BUILTIN_TOOLS

        desc = BUILTIN_TOOLS["spawn_agent"].description
        assert "no shared context, memory, or files" not in desc
        assert "conversation history" in desc


class TestReconciliation:
    """Follow-up: no context_payload promise, neutral identity, no freshness guarantee."""

    def test_system_and_legacy_do_not_promise_context_payload_delivery(self) -> None:
        for prompt in (_render_runtime_prompt("default"), _render_legacy()):
            assert "or in context_payload" not in prompt
            assert "context_payload," not in _tool_line(prompt, "spawn_agent")

    def test_no_shared_memory_promise(self) -> None:
        prompt = _render_runtime_prompt("default")
        assert "They share the same persistent memory" not in prompt

    def test_neutral_deployment_identity(self) -> None:
        for prompt in (_render_runtime_prompt("default"), _render_legacy()):
            assert "running on the user's home server" not in prompt

    def test_no_guaranteed_model_freshness(self) -> None:
        for prompt in (_render_runtime_prompt("default"), _render_legacy()):
            assert "always injected fresh" not in prompt

    def test_legacy_shell_block_has_no_trusted_directories_prose(self) -> None:
        assert "trusted directories" not in _render_legacy()
