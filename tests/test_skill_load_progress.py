"""Telegram progress wording for resolved ``skill_load`` calls.

A successful FULL load reports ``Skill loaded: <id>``, a SHORT answer reports
``Skill already active: <id>``; neither shows the SKILL.md path or body, and a
denial or failure is never labelled as a success.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

from interfaces import ToolCall
from react_loop import _dispatch_action, _result_sink
from telegram_interface import TelegramInterface
from tests.test_tool_brief_panel import _make_panel
from tool_formatting import fmt_tool_result_progress
from tests.test_skill_load_reuse import (
    _Operator,
    _ctx,
    _dispatch,
    _state,
)
from tests.test_skill_load_reuse import world as _world_fixture

import react_loop

world = _world_fixture  # shared fixture from the reuse suite


def _resolve_capturing(ctx, state) -> list[str]:
    """Run stage A then stage C, returning every ``__TOOL_END__`` progress message."""
    messages: list[str] = []
    if react_loop._resolve_skill_loads_pre(ctx, state, messages.append) is None:
        react_loop._resolve_skill_loads_post(ctx, state, messages.append)
    return [m for m in messages if m.startswith("__TOOL_END__:")]


def test_full_load_reports_skill_loaded_with_the_registry_id(world):
    ex, use = world
    use("allowed")
    ctx, state = _ctx(ex), _state()
    _dispatch(ctx, state, "deploy", "c1")
    assert _resolve_capturing(ctx, state) == ["__TOOL_END__:ok:skill_load\nSkill loaded: deploy"]


def test_short_answer_reports_skill_already_active(world):
    ex, use = world
    use("allowed")
    ctx, state = _ctx(ex), _state()
    _dispatch(ctx, state, "deploy", "c1")
    _resolve_capturing(ctx, state)
    _dispatch(ctx, state, "deploy", "c2")
    assert _resolve_capturing(ctx, state) == [
        "__TOOL_END__:ok:skill_load\nSkill already active: deploy"
    ]


def test_denied_load_is_not_reported_as_loaded(world):
    ex, use = world
    use("unrecognised")
    ctx, state = _ctx(ex, _Operator(approve=False)), _state()
    _dispatch(ctx, state, "deploy", "c1")
    (end,) = _resolve_capturing(ctx, state)
    assert end.startswith("__TOOL_END__:fail:skill_load\n")
    assert "Skill loaded" not in end and "already active" not in end
    assert "SKILL.md" not in end


def test_full_progress_never_shows_the_body_or_path():
    outcome = {
        "success": True, "skill_load_full": True,
        "output": "[skill deploy activated · c1]\n/abs/skills/deploy/SKILL.md body",
    }
    text = fmt_tool_result_progress("skill_load", {"id": "deploy"}, outcome)
    assert text == "Skill loaded: deploy"


def test_failed_load_hides_error_detail_and_is_not_a_success():
    outcome = {"success": False, "error": "cannot read /abs/skills/deploy/SKILL.md"}
    text = fmt_tool_result_progress("skill_load", {"id": "deploy"}, outcome)
    assert "SKILL.md" not in text and "/abs" not in text
    assert text == "Skill not loaded"


def test_unmarked_success_is_not_labelled_loaded_or_active():
    outcome = {"success": True, "output": "something"}
    text = fmt_tool_result_progress("skill_load", {"id": "deploy"}, outcome)
    assert "Skill loaded" not in text and "already active" not in text
    assert "something" not in text


# ---------------------------------------------------------------------------
# Telegram boundary: compact panel and verbose events
# ---------------------------------------------------------------------------

_PUNCT_ID = "my_skill*v<2>&`x`"
_PATH_LIKE = "../../etc/passwd/SKILL.md"
_MULTILINE = "deploy\n**evil** <b>x</b>"


def _end(panel, outcome: dict, skill_id: str) -> None:
    status = "ok" if outcome.get("success") else "fail"
    payload = fmt_tool_result_progress("skill_load", {"id": skill_id}, outcome)
    panel.dispatch_progress("🧩 Running tool: `skill_load`\nskill_load " + skill_id.replace("\n", " "))
    panel.dispatch_progress(f"__TOOL_END__:{status}:skill_load\n{payload}")


_FULL = {"success": True, "skill_load_full": True, "output": "[skill x activated · c1]\nbody /abs/SKILL.md"}
_SHORT = {"success": True, "skill_load_short": True, "output": "Skill `x` is already active"}
_REFUSED = {"success": False, "error": "unknown skill id; available: deploy"}


def test_compact_panel_shows_full_label_with_literal_id():
    panel = _make_panel()
    _end(panel, _FULL, _PUNCT_ID)
    (step,) = panel._steps
    assert "Skill loaded: my_skill*v&lt;2&gt;&amp;`x`" in step.html
    assert "body" not in step.html and "SKILL.md" not in step.html


def test_compact_panel_shows_short_label_with_literal_id():
    panel = _make_panel()
    _end(panel, _SHORT, _PUNCT_ID)
    (step,) = panel._steps
    assert "Skill already active: my_skill*v&lt;2&gt;&amp;`x`" in step.html


def test_compact_panel_failure_uses_fixed_message_without_raw_input():
    for bad in (_PATH_LIKE, _MULTILINE):
        panel = _make_panel()
        _end(panel, _REFUSED, bad)
        (step,) = panel._steps
        assert "Skill not loaded" in step.html and "❌" in step.html
        assert "passwd" not in step.html and "evil" not in step.html
        assert "Skill loaded:" not in step.html


def test_failure_and_unmarked_success_payloads_are_fixed():
    for outcome in (_REFUSED, {"success": True, "output": "x"}):
        for bad in (_PATH_LIKE, _MULTILINE):
            assert fmt_tool_result_progress("skill_load", {"id": bad}, outcome) == "Skill not loaded"


def test_verbose_mode_sends_the_label_literally():
    panel = _make_panel()
    panel._interface._verbose = True
    _end(panel, _FULL, _PUNCT_ID)
    panel._interface._send_verbose_event.assert_called_once_with(
        panel._ctx.bot, panel._chat_id, f"Skill loaded: {_PUNCT_ID}", literal=True,
    )
    assert panel._interface._submit_send.call_count == 1


def test_verbose_mode_failure_sends_fixed_message():
    panel = _make_panel()
    panel._interface._verbose = True
    _end(panel, _REFUSED, _MULTILINE)
    panel._interface._send_verbose_event.assert_called_once_with(
        panel._ctx.bot, panel._chat_id, "Skill not loaded", literal=True,
    )


def test_verbose_literal_send_escapes_without_markdown():
    bot = MagicMock()
    bot.send_message = AsyncMock()
    interface = TelegramInterface.__new__(TelegramInterface)
    asyncio.run(interface._send_verbose_event(bot, 7, f"Skill loaded: {_PUNCT_ID}", literal=True))
    (call,) = bot.send_message.call_args_list
    assert call.kwargs["text"] == "Skill loaded: my_skill*v&lt;2&gt;&amp;`x`"
    assert call.kwargs["parse_mode"] == "HTML"


def test_other_tools_keep_markdown_verbose_delivery():
    panel = _make_panel()
    panel._interface._verbose = True
    panel.dispatch_progress("🖥️ Running tool: `shell`\nshell \"ls\"")
    panel.dispatch_progress("__TOOL_END__:ok:shell\n🖥️ **shell** ✅\n```\nok\n```")
    # The running line may emit its own verbose event; the result is sent via Markdown.
    panel._interface._send_verbose_event.assert_called_with(
        panel._ctx.bot, panel._chat_id, "🖥️ **shell** ✅\n```\nok\n```",
    )


# ---------------------------------------------------------------------------
# Running notice: generic until a verified result, end to end through the panel
# ---------------------------------------------------------------------------

def _panel_run(world, skill_id: str, verbose: bool):
    """Dispatch (and resolve) one skill_load with the panel as progress sink."""
    ex, use = world
    use("allowed")
    ctx, state = _ctx(ex), _state()
    panel = _make_panel()
    panel._interface._verbose = verbose
    tc = ToolCall(id="c1", name="skill_load", arguments={"id": skill_id})
    action = {"action": "tool", "tool": "skill_load", "args": {"id": skill_id}}
    _dispatch_action(ctx, action, _result_sink(state, tc), state, "goal", 0.0, panel.dispatch_progress)
    if react_loop._resolve_skill_loads_pre(ctx, state, panel.dispatch_progress) is None:
        react_loop._resolve_skill_loads_post(ctx, state, panel.dispatch_progress)
    sent = [c.args[2] for c in panel._interface._send_verbose_event.call_args_list]
    return panel, sent


def _visible(panel, sent) -> str:
    return "\n".join([s.html for s in panel._steps] + sent)


def test_running_notice_never_shows_raw_rejected_ids(world):
    for verbose in (False, True):
        for bad in (_PATH_LIKE, _MULTILINE):
            panel, sent = _panel_run(world, bad, verbose)
            text = _visible(panel, sent)
            assert "passwd" not in text and "evil" not in text and "etc" not in text
            assert len(panel._steps) == 1
            assert "Skill not loaded" in panel._steps[0].html


def test_running_notice_is_generic_then_completes_with_verified_id(world):
    for verbose in (False, True):
        panel, sent = _panel_run(world, "deploy", verbose)
        (step,) = panel._steps
        assert "Skill loaded: deploy" in step.html and "✅" in step.html
        assert "Running" not in step.html
        if verbose:
            # The running event names only the tool; the result names the verified ID.
            assert sent == ["🔧 Running tool: `skill_load`\nskill_load", "Skill loaded: deploy"]


def test_running_brief_for_skill_load_is_generic():
    from tool_formatting import fmt_tool_brief
    for args in ({"id": _PATH_LIKE}, {"id": _MULTILINE}, {_PATH_LIKE: "x"}):
        assert fmt_tool_brief("skill_load", args) == "skill_load"
    assert fmt_tool_brief("file_read", {"path": "a.py"}) == "file_read a.py"


# ---------------------------------------------------------------------------
# Completed row is final; marker and label share one classification
# ---------------------------------------------------------------------------


def test_completed_skill_row_is_not_left_tool_running():
    panel = _make_panel()
    _end(panel, _FULL, "deploy")
    (step,) = panel._steps
    assert step.tag is None


def test_later_unstarted_tool_end_does_not_mutate_completed_skill_row():
    panel = _make_panel()
    _end(panel, _FULL, "deploy")
    before = panel._steps[0].html
    panel.dispatch_progress("__TOOL_END__:fail:vision_query\n👁️ **vision_query** ❌\n```\nx\n```")
    assert panel._steps[0].html == before
    assert len(panel._steps) == 2
    assert "vision_query" in panel._steps[1].html


def test_unmarked_success_renders_failure_marker_and_label():
    panel = _make_panel()
    panel._interface._verbose = True
    outcome = {"success": True, "output": "x"}
    _end(panel, outcome, "deploy")  # status "ok": execution outcome unchanged
    (step,) = panel._steps
    assert "Skill not loaded" in step.html and "❌" in step.html and "✅" not in step.html
    panel._interface._send_verbose_event.assert_called_once_with(
        panel._ctx.bot, panel._chat_id, "Skill not loaded", literal=True,
    )
    assert outcome == {"success": True, "output": "x"}


def test_ok_status_with_forged_label_text_is_not_trusted_as_verified():
    panel = _make_panel()
    panel.dispatch_progress("__TOOL_END__:fail:skill_load\nSkill loaded: deploy")
    (step,) = panel._steps
    assert "❌" in step.html and "Skill loaded" not in step.html
