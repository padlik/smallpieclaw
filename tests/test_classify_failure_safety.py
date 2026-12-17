"""classify_failure never lets a hostile exception break the caller's recovery path."""

from __future__ import annotations

import logging

import pytest

import agent_logging
import mcp_oauth
import model_registry
import react_loop
import scheduler
from builtin_tools import context_io, secrets_log, shell


class _BadStr(Exception):
    calls = 0

    def __str__(self) -> str:
        type(self).calls += 1
        raise RuntimeError("broken __str__")


class _BadAttrs(Exception):
    @property
    def code(self):  # noqa: D401 - hostile property
        raise RuntimeError("broken code")

    @property
    def http_status(self):
        raise RuntimeError("broken status")


def test_class_only_does_not_format_message() -> None:
    _BadStr.calls = 0
    info = agent_logging.classify_failure(_BadStr(), with_message=False)
    assert (info.error_type, info.message) == ("_BadStr", "")
    assert _BadStr.calls == 0


def test_broken_str_falls_back_to_placeholder() -> None:
    info = agent_logging.classify_failure(_BadStr())
    assert info.error_type == "_BadStr"
    assert info.message == "<unprintable _BadStr>"


def test_broken_optional_attributes_are_ignored() -> None:
    info = agent_logging.classify_failure(_BadAttrs("x"))
    assert (info.error_type, info.http_status, info.message) == ("_BadAttrs", None, "x")


def test_broken_response_status_is_ignored() -> None:
    class _Resp:
        @property
        def status_code(self):
            raise RuntimeError("boom")

    exc = Exception("y")
    exc.response = _Resp()  # type: ignore[attr-defined]
    assert agent_logging.classify_failure(exc).http_status is None


@pytest.mark.parametrize("helper", [
    lambda e: mcp_oauth._log_oauth_failure("m", e, with_message=False),
    lambda e: scheduler._log_sched_failure("m", e, with_message=False),
    lambda e: shell._log_tool_failure("m", e, with_message=False),
    lambda e: secrets_log._log_tool_failure("m", e, with_message=False),
    lambda e: context_io._log_tool_failure("m", e, with_message=False),
    lambda e: react_loop._log_handled("m", e, with_message=False),
    lambda e: model_registry._log_handled("m", e),
])
def test_class_only_helpers_never_format_message(helper) -> None:
    _BadStr.calls = 0
    helper(_BadStr())
    assert _BadStr.calls == 0


def test_log_failure_with_broken_str_does_not_raise(caplog) -> None:
    with caplog.at_level(logging.WARNING):
        agent_logging.log_failure("t", "m", agent_logging.classify_failure(_BadStr()))
