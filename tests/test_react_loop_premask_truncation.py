"""REQ-04: react_loop masks before it truncates log previews (synthetic data).

A cut taken before masking can leave a prefix of a secret that the log
chain's later full-needle masking no longer recognizes. Both previews must be
masked first, then bounded.
"""

from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest
from structlog.testing import capture_logs

import react_loop
from tests.test_execution_disposition import _ctx, _factory

SECRET = "SYNTHsecretVALUE0123456789"
PREFIX = SECRET[:10]


def test_shorthand_args_preview_masks_before_cut() -> None:
    raw = "x" * 190 + SECRET  # the 200-char cut falls inside the secret
    with capture_logs() as logs:
        react_loop._normalize_shorthand_action({"action": "shell", "args": raw}, needles=(SECRET,))
    (record,) = [r for r in logs if r.get("event") == "Shorthand action args is not JSON; wrapping in _raw"]
    preview = record["args_preview"]
    assert len(preview) <= 200
    assert PREFIX not in preview
    assert preview.startswith("x" * 190)


def test_shorthand_args_preview_without_needles_is_still_bounded() -> None:
    with capture_logs() as logs:
        react_loop._normalize_shorthand_action({"action": "shell", "args": "y" * 500})
    (record,) = [r for r in logs if "args_preview" in r]
    assert record["args_preview"] == "y" * 200


def test_action_from_turn_passes_context_needles_to_shorthand(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[str, ...]] = []

    def _spy(action_obj: dict, *, needles: tuple[str, ...] = ()) -> dict:
        seen.append(needles)
        return action_obj

    monkeypatch.setattr(react_loop, "_normalize_shorthand_action", _spy)
    registry = SimpleNamespace(log_needles=lambda: [SECRET])
    ctx = SimpleNamespace(builtin_executor=SimpleNamespace(_secret_registry=registry))
    turn = SimpleNamespace(raw='{"action": "finish", "result": "ok"}', text_from_native=False, tool_calls=None)
    state = SimpleNamespace(json_fail_streak=0, messages=[])
    react_loop._action_from_turn(turn, state, ctx=ctx)
    assert seen == [(SECRET,)]


def test_plan_description_masks_before_cut(caplog: pytest.LogCaptureFixture) -> None:
    calls: list = []
    ctx = _ctx()
    registry = SimpleNamespace(log_needles=lambda: [SECRET])
    ctx.builtin_executor = SimpleNamespace(_sub_agent_factory=_factory({}, calls), _secret_registry=registry)
    plan = {
        "description": "d" * 50 + SECRET,  # the 60-char cut falls inside the secret
        "steps": [{"id": "s1", "tool": "shell", "args": {"command": "x"}}],
        "timeout": 30,
    }
    with caplog.at_level(logging.INFO, logger="react_loop"):
        react_loop._run_plan(ctx, plan, 8, lambda _m: None, on_disposition=lambda _d: None)
    (line,) = [r.getMessage() for r in caplog.records if r.getMessage().startswith("plan | description:")]
    shown = line.removeprefix("plan | description: ")
    assert len(shown) <= 60
    assert PREFIX not in line
    assert shown.startswith("d" * 50)
