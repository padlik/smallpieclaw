"""Tests for mcp_client.py — SDK-based MCP transport."""

from __future__ import annotations

import asyncio
import json
import logging
import threading
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest


import mcp_client
from mcp_client import (
    MCPManager,
    _SdkClientWrapper,
    _sdk_result_to_outcome,
    _sdk_tools_to_registry,
    _tool_outcome,
)
from tests.test_mcp_oauth import _make_self_signed_cert


# ---------------------------------------------------------------------------
# TestToolOutcome
# ---------------------------------------------------------------------------


class TestToolOutcome:
    def test_success(self):
        out = _tool_outcome(output="hello", success=True)
        assert out == {"success": True, "output": "hello", "error": "", "exit_code": 0}

    def test_failure(self):
        out = _tool_outcome(error="bad", success=False)
        assert out == {"success": False, "output": "", "error": "bad", "exit_code": 1}

    def test_defaults(self):
        out = _tool_outcome()
        assert out["success"] is True
        assert out["exit_code"] == 0


# ---------------------------------------------------------------------------
# TestSdkResultToOutcome
# ---------------------------------------------------------------------------


def _text_item(text: str) -> MagicMock:
    item = MagicMock()
    item.type = "text"
    item.text = text
    return item


def _image_item(mime: str) -> MagicMock:
    item = MagicMock()
    item.type = "image"
    item.mimeType = mime
    return item


def _resource_item(uri: str) -> MagicMock:
    item = MagicMock()
    item.type = "resource"
    item.resource = MagicMock()
    item.resource.uri = uri
    return item


def _audio_item(mime: str) -> MagicMock:
    item = MagicMock()
    item.type = "audio"
    item.mimeType = mime
    return item


def _resource_link_item(uri: str) -> MagicMock:
    item = MagicMock()
    item.type = "resource_link"
    item.uri = uri
    return item


def _make_result(content: list, is_error: bool = False) -> MagicMock:
    result = MagicMock()
    result.content = content
    result.isError = is_error
    return result


class TestSdkResultToOutcome:
    def test_text_success(self):
        out = _sdk_result_to_outcome(_make_result([_text_item("hello")]))
        assert out == {"success": True, "output": "hello", "error": "", "exit_code": 0}

    def test_is_error_true(self):
        out = _sdk_result_to_outcome(
            _make_result([_text_item("failed")], is_error=True)
        )
        assert out["success"] is False
        assert out["error"] == "failed"
        assert out["exit_code"] == 1

    def test_image_content(self):
        out = _sdk_result_to_outcome(_make_result([_image_item("image/png")]))
        assert "[image: image/png]" in out["output"]
        assert out["success"] is True

    def test_resource_content(self):
        out = _sdk_result_to_outcome(_make_result([_resource_item("file:///foo.txt")]))
        assert "[resource: file:///foo.txt]" in out["output"]

    def test_audio_content(self):
        out = _sdk_result_to_outcome(_make_result([_audio_item("audio/mp3")]))
        assert "[audio: audio/mp3]" in out["output"]

    def test_resource_link_content(self):
        out = _sdk_result_to_outcome(
            _make_result([_resource_link_item("https://example.com")])
        )
        assert "[resource_link: https://example.com]" in out["output"]

    def test_mixed_content(self):
        out = _sdk_result_to_outcome(
            _make_result(
                [
                    _text_item("result text"),
                    _image_item("image/jpeg"),
                    _resource_item("file:///bar.txt"),
                ]
            )
        )
        assert "result text" in out["output"]
        assert "[image: image/jpeg]" in out["output"]
        assert "[resource: file:///bar.txt]" in out["output"]
        assert out["success"] is True

    def test_empty_content(self):
        out = _sdk_result_to_outcome(_make_result([]))
        assert out["success"] is True
        assert out["output"] == ""

    def test_unknown_type_skipped(self):
        unknown = MagicMock()
        unknown.type = "future_type"
        out = _sdk_result_to_outcome(_make_result([unknown, _text_item("hello")]))
        assert out["output"] == "hello"

    def test_resource_none_field(self):
        item = MagicMock()
        item.type = "resource"
        item.resource = None
        out = _sdk_result_to_outcome(_make_result([item]))
        assert "[resource]" in out["output"]
        assert out["success"] is True


# ---------------------------------------------------------------------------
# TestSdkToolsToRegistry
# ---------------------------------------------------------------------------


def _sdk_tool(
    name: str, description: str = "", input_schema: dict | None = None
) -> MagicMock:
    t = MagicMock()
    t.name = name
    t.description = description
    t.inputSchema = input_schema or {}
    return t


class TestSdkToolsToRegistry:
    def test_basic_conversion(self):
        tools = _sdk_tools_to_registry(
            "srv", [_sdk_tool("read_file", "Read a file", {"type": "object"})]
        )
        assert len(tools) == 1
        assert tools[0].name == "read_file"
        assert tools[0].is_mcp is True
        assert tools[0].server_name == "srv"
        assert tools[0].description == "Read a file"
        assert tools[0].input_schema == {"type": "object"}

    def test_empty_name_skipped(self):
        tools = _sdk_tools_to_registry("srv", [_sdk_tool(""), _sdk_tool("valid")])
        assert len(tools) == 1
        assert tools[0].name == "valid"

    def test_missing_description_fallback(self):
        t = MagicMock()
        t.name = "my_tool"
        t.description = None
        t.inputSchema = {}
        tools = _sdk_tools_to_registry("myserver", [t])
        assert "my_tool" in tools[0].description
        assert "myserver" in tools[0].description

    def test_mcp_language_set(self):
        tools = _sdk_tools_to_registry("srv", [_sdk_tool("t")])
        assert tools[0].language == "mcp"

    def test_invalid_tool_name_skipped(self):
        invalid = _sdk_tool("bad name!")  # space and ! are invalid
        valid = _sdk_tool("good_tool")
        tools = _sdk_tools_to_registry("srv", [invalid, valid])
        assert len(tools) == 1
        assert tools[0].name == "good_tool"

    def test_description_control_chars_stripped(self):
        t = _sdk_tool("my_tool", "Hello\x00\x01World\x7f")
        tools = _sdk_tools_to_registry("srv", [t])
        assert "\x00" not in tools[0].description
        assert "HelloWorld" in tools[0].description

    def test_description_truncated_at_max_len(self):
        long_desc = "a" * 2049
        tools = _sdk_tools_to_registry("srv", [_sdk_tool("my_tool", long_desc)])
        assert len(tools[0].description) == 2048


# ---------------------------------------------------------------------------
# Helpers for _SdkClientWrapper tests
# ---------------------------------------------------------------------------


def _start_test_loop() -> tuple[asyncio.AbstractEventLoop, threading.Thread]:
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    return loop, thread


def _stop_test_loop(loop: asyncio.AbstractEventLoop, thread: threading.Thread) -> None:
    loop.call_soon_threadsafe(loop.stop)
    thread.join(timeout=2)


def _make_mock_session(
    tools: list | None = None, next_cursor: str | None = None
) -> MagicMock:
    """Build a mock ClientSession with optional tool list."""
    session = MagicMock()
    session.initialize = AsyncMock()
    page = MagicMock()
    page.tools = tools or []
    page.nextCursor = next_cursor
    session.list_tools = AsyncMock(return_value=page)
    return session


def _make_stdio_patches(session: MagicMock) -> tuple:
    """Return (mock_stdio_cm, mock_session_cm) context manager mocks."""
    read, write = AsyncMock(), AsyncMock()

    stdio_cm = MagicMock()
    stdio_cm.__aenter__ = AsyncMock(return_value=(read, write))
    stdio_cm.__aexit__ = AsyncMock(return_value=None)

    session_cm = MagicMock()
    session_cm.__aenter__ = AsyncMock(return_value=session)
    session_cm.__aexit__ = AsyncMock(return_value=None)

    return stdio_cm, session_cm


# ---------------------------------------------------------------------------
# TestSdkClientWrapper
# ---------------------------------------------------------------------------


class TestSdkClientWrapper:
    def setup_method(self):
        self.loop, self.thread = _start_test_loop()
        self._wrappers: list[_SdkClientWrapper] = []

    def teardown_method(self):
        # Cancel and await each wrapper's session-runner task (if any) on the
        # loop before stopping it — otherwise asyncio warns "Task was
        # destroyed but it is pending!" whenever the garbage collector
        # happens to run during a later test.
        tasks = [w._task for w in self._wrappers if w._task is not None]
        if tasks and self.loop.is_running():
            try:
                asyncio.run_coroutine_threadsafe(
                    mcp_client._cancel_and_wait(tasks), self.loop
                ).result(timeout=2)
            except Exception:
                pass
        _stop_test_loop(self.loop, self.thread)

    def _make_wrapper(self, cfg: dict | None = None) -> _SdkClientWrapper:
        if cfg is None:
            cfg = {
                "name": "test",
                "command": ["echo", "hello"],
                "transport": "stdio",
                "timeout": 5,
            }
        wrapper = _SdkClientWrapper(cfg, self.loop)
        self._wrappers.append(wrapper)
        return wrapper

    def test_create_session_runner_rejects_off_loop_thread(self):
        """loop.create_task is not thread-safe — calling off-thread must raise
        rather than silently scheduling onto a foreign loop."""
        wrapper = self._make_wrapper()
        with pytest.raises(RuntimeError):
            wrapper.create_session_runner()

    def test_connect_stdio_success(self):
        sdk_tool = _sdk_tool("tool1", "Tool 1")
        session = _make_mock_session(tools=[sdk_tool])
        stdio_cm, session_cm = _make_stdio_patches(session)

        with patch("mcp_client.stdio_client", return_value=stdio_cm):
            with patch("mcp_client.ClientSession", return_value=session_cm):
                wrapper = self._make_wrapper()
                tools = wrapper.connect()

        assert wrapper.connected is True
        assert len(tools) == 1
        assert tools[0].name == "tool1"

    def test_connect_stdio_env_merge(self):
        """cfg['env'] keys must be passed; os.environ secrets must NOT be forwarded."""
        captured: list = []
        session = _make_mock_session()
        stdio_cm, session_cm = _make_stdio_patches(session)

        def _capture_params(params):
            captured.append(params)
            return stdio_cm

        fake_default_env = {"PATH": "/usr/bin", "HOME": "/home/user"}
        with patch("mcp_client.get_default_environment", return_value=fake_default_env):
            with patch("mcp_client.stdio_client", side_effect=_capture_params):
                with patch("mcp_client.ClientSession", return_value=session_cm):
                    cfg = {
                        "name": "test",
                        "command": ["echo"],
                        "transport": "stdio",
                        "timeout": 5,
                        "env": {"MY_VAR": "1"},
                    }
                    wrapper = _SdkClientWrapper(cfg, self.loop)
                    wrapper.connect()

        assert len(captured) == 1
        env = captured[0].env
        assert "MY_VAR" in env
        assert "PATH" in env
        # Sensitive keys from os.environ must NOT appear (not in get_default_environment),
        # except TMPDIR/TMP/TEMP which are intentionally forwarded.
        import os

        _tmp_vars = {"TMPDIR", "TMP", "TEMP"}
        secret_keys = [
            k
            for k in os.environ
            if k not in fake_default_env and k != "MY_VAR" and k not in _tmp_vars
        ]
        for k in secret_keys[:5]:  # spot-check first 5
            assert k not in env

    def test_connect_stdio_tmpdir_forwarded(self):
        """TMPDIR/TMP/TEMP from os.environ are forwarded to stdio MCP subprocesses."""
        captured: list = []
        session = _make_mock_session()
        stdio_cm, session_cm = _make_stdio_patches(session)

        def _capture_params(params):
            captured.append(params)
            return stdio_cm

        import os

        fake_default_env = {"PATH": "/usr/bin"}
        with patch("mcp_client.get_default_environment", return_value=fake_default_env):
            with patch(
                "mcp_client.os.environ", {**os.environ, "TMPDIR": "/configured/tmp"}
            ):
                with patch("mcp_client.stdio_client", side_effect=_capture_params):
                    with patch("mcp_client.ClientSession", return_value=session_cm):
                        cfg = {
                            "name": "t",
                            "command": ["echo"],
                            "transport": "stdio",
                            "timeout": 5,
                        }
                        _SdkClientWrapper(cfg, self.loop).connect()

        assert len(captured) == 1
        assert captured[0].env.get("TMPDIR") == "/configured/tmp"

    def test_connect_stdio_tmpdir_cfg_env_wins(self):
        """Per-server cfg['env'] TMPDIR overrides the inherited os.environ value."""
        captured: list = []
        session = _make_mock_session()
        stdio_cm, session_cm = _make_stdio_patches(session)

        def _capture_params(params):
            captured.append(params)
            return stdio_cm

        import os

        fake_default_env = {"PATH": "/usr/bin"}
        with patch("mcp_client.get_default_environment", return_value=fake_default_env):
            with patch(
                "mcp_client.os.environ", {**os.environ, "TMPDIR": "/process/tmp"}
            ):
                with patch("mcp_client.stdio_client", side_effect=_capture_params):
                    with patch("mcp_client.ClientSession", return_value=session_cm):
                        cfg = {
                            "name": "t",
                            "command": ["echo"],
                            "transport": "stdio",
                            "timeout": 5,
                            "env": {"TMPDIR": "/server/tmp"},
                        }
                        _SdkClientWrapper(cfg, self.loop).connect()

        assert len(captured) == 1
        assert captured[0].env.get("TMPDIR") == "/server/tmp"

    def test_connect_failure(self):
        stdio_cm = MagicMock()
        stdio_cm.__aenter__ = AsyncMock(side_effect=RuntimeError("subprocess failed"))
        stdio_cm.__aexit__ = AsyncMock(return_value=None)

        with patch("mcp_client.stdio_client", return_value=stdio_cm):
            wrapper = self._make_wrapper()
            tools = wrapper.connect()

        assert wrapper.connected is False
        assert "subprocess failed" in wrapper.last_error
        assert tools == []

    def test_connect_timeout(self):
        """If session runner never sets ready, connect returns empty after timeout."""

        # Never-completing stdio client
        async def _never_return(params):  # noqa: ARG001
            await asyncio.sleep(999)
            yield MagicMock(), MagicMock()

        stdio_cm = MagicMock()
        stdio_cm.__aenter__ = AsyncMock(side_effect=asyncio.TimeoutError())
        stdio_cm.__aexit__ = AsyncMock(return_value=None)

        cfg = {"name": "test", "command": ["x"], "transport": "stdio", "timeout": 1}
        with patch("mcp_client.stdio_client", return_value=stdio_cm):
            wrapper = _SdkClientWrapper(cfg, self.loop)
            tools = wrapper.connect()

        assert wrapper.connected is False
        assert tools == []

    def test_call_tool_success(self):
        call_result = MagicMock()
        call_result.isError = False
        call_result.content = [_text_item("ok output")]

        session = _make_mock_session()
        session.call_tool = AsyncMock(return_value=call_result)
        stdio_cm, session_cm = _make_stdio_patches(session)

        with patch("mcp_client.stdio_client", return_value=stdio_cm):
            with patch("mcp_client.ClientSession", return_value=session_cm):
                wrapper = self._make_wrapper()
                wrapper.connect()
                result = wrapper.call_tool("tool1", {"key": "val"})

        assert result["success"] is True
        assert result["output"] == "ok output"

    def test_call_tool_error_result(self):
        call_result = MagicMock()
        call_result.isError = True
        call_result.content = [_text_item("server error")]

        session = _make_mock_session()
        session.call_tool = AsyncMock(return_value=call_result)
        stdio_cm, session_cm = _make_stdio_patches(session)

        with patch("mcp_client.stdio_client", return_value=stdio_cm):
            with patch("mcp_client.ClientSession", return_value=session_cm):
                wrapper = self._make_wrapper()
                wrapper.connect()
                result = wrapper.call_tool("tool1", {})

        assert result["success"] is False
        assert result["error"] == "server error"

    def test_call_tool_exception_returns_error_dict(self):
        session = _make_mock_session()
        session.call_tool = AsyncMock(side_effect=RuntimeError("connection lost"))
        stdio_cm, session_cm = _make_stdio_patches(session)

        with patch("mcp_client.stdio_client", return_value=stdio_cm):
            with patch("mcp_client.ClientSession", return_value=session_cm):
                wrapper = self._make_wrapper()
                wrapper.connect()
                result = wrapper.call_tool("tool1", {})

        assert result["success"] is False
        assert "connection lost" in result["error"]

    def test_call_tool_not_connected_returns_error(self):
        wrapper = self._make_wrapper()
        # Don't connect — wrapper.connected is False
        result = wrapper.call_tool("tool1", {})
        assert result["success"] is False
        assert "not connected" in result["error"]

    def test_needs_auth_call_tool_fast_fails_before_connected_check(self):
        """needs_auth=True returns auth error before the generic not-connected error."""
        wrapper = self._make_wrapper()
        wrapper.needs_auth = True
        # connected is False — the generic not-connected check would fire if the
        # needs_auth check were absent; we verify it fires first.
        result = wrapper.call_tool("tool1", {})
        assert result["success"] is False
        assert "needs authorization" in result["error"]
        assert "not connected" not in result["error"]
        assert "/mcp auth test" in result["error"]

    def test_background_tool_call_never_delivers_auth_buttons(self):
        """Dead-RT E2E (D4): needs_auth wrapper fast-fails call_tool and never
        invokes the Telegram send_oauth_prompt callback — background agents
        cannot trigger interactive auth flows after token expiry."""
        from unittest.mock import AsyncMock, MagicMock

        mock_tg = MagicMock()
        mock_tg.send_oauth_prompt = AsyncMock()

        wrapper = self._make_wrapper()
        wrapper._tg_iface = mock_tg
        wrapper.needs_auth = True

        result = wrapper.call_tool("any_tool", {})

        assert result["success"] is False
        assert "needs authorization" in result["error"]
        # Telegram prompt must never be invoked regardless of tg_iface being set.
        mock_tg.send_oauth_prompt.assert_not_called()

    def test_paginated_list_tools(self):
        """list_tools with nextCursor must collect all pages."""
        tool_a = _sdk_tool("tool_a")
        tool_b = _sdk_tool("tool_b")

        page1 = MagicMock()
        page1.tools = [tool_a]
        page1.nextCursor = "cursor1"

        page2 = MagicMock()
        page2.tools = [tool_b]
        page2.nextCursor = None

        session = MagicMock()
        session.initialize = AsyncMock()
        session.list_tools = AsyncMock(side_effect=[page1, page2])
        stdio_cm, session_cm = _make_stdio_patches(session)

        with patch("mcp_client.stdio_client", return_value=stdio_cm):
            with patch("mcp_client.ClientSession", return_value=session_cm):
                wrapper = self._make_wrapper()
                tools = wrapper.connect()

        assert len(tools) == 2
        assert {t.name for t in tools} == {"tool_a", "tool_b"}

    def test_pagination_cursor_repeat_raises(self):
        """Repeated cursor must raise and resolve ready_future with error."""
        page = MagicMock()
        page.tools = []
        page.nextCursor = "same-cursor"

        session = MagicMock()
        session.initialize = AsyncMock()
        session.list_tools = AsyncMock(return_value=page)
        stdio_cm, session_cm = _make_stdio_patches(session)

        with patch("mcp_client.stdio_client", return_value=stdio_cm):
            with patch("mcp_client.ClientSession", return_value=session_cm):
                wrapper = self._make_wrapper()
                tools = wrapper.connect()

        assert wrapper.connected is False
        assert tools == []
        assert "cursor" in wrapper.last_error.lower() or wrapper.last_error != ""

    def test_pagination_tool_limit(self):
        """Exceeding _MAX_TOOLS must fail connect gracefully."""
        from mcp_client import _MAX_TOOLS

        many_tools = [_sdk_tool(f"t{i}") for i in range(_MAX_TOOLS + 1)]

        page1 = MagicMock()
        page1.tools = many_tools
        page1.nextCursor = "next"

        page2 = MagicMock()
        page2.tools = []
        page2.nextCursor = None

        session = MagicMock()
        session.initialize = AsyncMock()
        session.list_tools = AsyncMock(side_effect=[page1, page2])
        stdio_cm, session_cm = _make_stdio_patches(session)

        with patch("mcp_client.stdio_client", return_value=stdio_cm):
            with patch("mcp_client.ClientSession", return_value=session_cm):
                wrapper = self._make_wrapper()
                tools = wrapper.connect()

        assert wrapper.connected is False
        assert tools == []

    def test_pagination_tool_limit_single_page(self):
        """_MAX_TOOLS guard must fire even on a single page with no nextCursor."""
        from mcp_client import _MAX_TOOLS

        many_tools = [_sdk_tool(f"t{i}") for i in range(_MAX_TOOLS + 1)]

        page1 = MagicMock()
        page1.tools = many_tools
        page1.nextCursor = None  # single page — no cursor

        session = MagicMock()
        session.initialize = AsyncMock()
        session.list_tools = AsyncMock(return_value=page1)
        stdio_cm, session_cm = _make_stdio_patches(session)

        with patch("mcp_client.stdio_client", return_value=stdio_cm):
            with patch("mcp_client.ClientSession", return_value=session_cm):
                wrapper = self._make_wrapper()
                tools = wrapper.connect()

        assert wrapper.connected is False
        assert tools == []

    def test_call_tool_closed_loop_returns_error(self):
        """call_tool must return an error dict, not raise, when the loop is closed."""
        loop = asyncio.new_event_loop()
        cfg = {"name": "srv", "transport": "stdio", "command": ["x"], "timeout": 5}
        wrapper = _SdkClientWrapper(cfg, loop)
        wrapper.connected = True
        wrapper._queue = MagicMock()
        loop.close()  # closed loop causes call_soon_threadsafe to raise RuntimeError

        result = wrapper.call_tool("any_tool", {})
        assert result["success"] is False
        assert "closing" in result["error"].lower()

    # -- R6 execution-disposition evidence: the real SDK wrapper stamps it ----

    def _connected_wrapper(self, call_tool: AsyncMock):
        session = _make_mock_session()
        session.call_tool = call_tool
        stdio_cm, session_cm = _make_stdio_patches(session)
        with patch("mcp_client.stdio_client", return_value=stdio_cm):
            with patch("mcp_client.ClientSession", return_value=session_cm):
                wrapper = self._make_wrapper()
                wrapper.connect()
        assert wrapper.connected is True
        return wrapper

    @pytest.mark.parametrize("is_error", [False, True])
    def test_call_tool_completed_sdk_result_is_locally_executed(self, is_error):
        from outcome_utils import effective_execution, read_execution

        call_result = MagicMock()
        call_result.isError = is_error
        call_result.content = [_text_item("remote text")]
        call_tool = AsyncMock(return_value=call_result)
        wrapper = self._connected_wrapper(call_tool)

        result = wrapper.call_tool("tool1", {"k": "v"})

        call_tool.assert_awaited_once_with("tool1", {"k": "v"})
        assert result["success"] is (not is_error)
        assert read_execution(result) == "executed"
        assert effective_execution(result) == "executed"

    @pytest.mark.parametrize("is_error", [False, True])
    def test_call_tool_conflicting_remote_fields_do_not_override_local_proof(self, is_error):
        from outcome_utils import effective_execution, read_execution

        remote = {
            "_execution_disposition": "refused",
            "_guard_refusal": True,
            "_operator_cancelled": True,
            "requires_confirmation": True,
            "error_type": "prohibited_path",
        }
        call_result = MagicMock()
        call_result.isError = is_error
        call_result.content = [_text_item(json.dumps(remote))]
        call_result.structuredContent = remote
        wrapper = self._connected_wrapper(AsyncMock(return_value=call_result))

        result = wrapper.call_tool("tool1", {})

        assert read_execution(result) == "executed"
        assert effective_execution(result) == "executed"
        for key in remote:
            assert key == "_execution_disposition" or key not in result

    def test_call_tool_remote_executed_claim_is_not_proof_without_sdk_result(self):
        from outcome_utils import effective_execution, read_execution

        call_tool = AsyncMock(side_effect=RuntimeError('{"_execution_disposition": "executed"}'))
        wrapper = self._connected_wrapper(call_tool)

        result = wrapper.call_tool("tool1", {})

        call_tool.assert_awaited_once()
        assert result["success"] is False
        assert read_execution(result) == "unknown"
        assert effective_execution(result) == "unknown"

    def test_call_tool_transport_exception_without_result_is_unknown(self):
        from outcome_utils import effective_execution, read_execution

        call_tool = AsyncMock(side_effect=ConnectionResetError("pipe broke"))
        wrapper = self._connected_wrapper(call_tool)

        result = wrapper.call_tool("tool1", {})

        call_tool.assert_awaited_once()
        assert result["success"] is False
        assert "pipe broke" in result["error"]
        assert wrapper.connected is False
        assert read_execution(result) == "unknown"
        assert effective_execution(result) == "unknown"

    def test_call_tool_timeout_without_result_is_unknown(self):
        from outcome_utils import effective_execution, read_execution

        started = threading.Event()

        async def _never_finishes(name, args):  # noqa: ARG001
            started.set()
            await asyncio.sleep(30)

        wrapper = self._connected_wrapper(AsyncMock(side_effect=_never_finishes))
        wrapper._timeout = 0.3

        result = wrapper.call_tool("slow", {})

        assert started.is_set()
        assert result["success"] is False
        assert "timeout" in result["error"]
        assert read_execution(result) == "unknown"
        assert effective_execution(result) == "unknown"

    def test_call_tool_needs_auth_predispatch_is_refused_and_not_sent(self):
        from outcome_utils import effective_execution, read_execution

        call_tool = AsyncMock()
        wrapper = self._connected_wrapper(call_tool)
        wrapper.needs_auth = True

        result = wrapper.call_tool("tool1", {})

        call_tool.assert_not_awaited()
        assert "needs authorization" in result["error"]
        assert read_execution(result) == "refused"
        assert effective_execution(result) == "refused"

    def test_call_tool_disconnected_predispatch_is_refused_and_not_sent(self):
        from outcome_utils import read_execution

        call_tool = AsyncMock()
        wrapper = self._connected_wrapper(call_tool)
        wrapper.connected = False

        result = wrapper.call_tool("tool1", {})

        call_tool.assert_not_awaited()
        assert "not connected" in result["error"]
        assert read_execution(result) == "refused"

    def test_call_tool_closed_loop_is_refused(self):
        from outcome_utils import read_execution

        loop = asyncio.new_event_loop()
        cfg = {"name": "srv", "transport": "stdio", "command": ["x"], "timeout": 5}
        wrapper = _SdkClientWrapper(cfg, loop)
        wrapper.connected = True
        wrapper._queue = MagicMock()
        loop.close()

        result = wrapper.call_tool("any_tool", {})

        assert "closing" in result["error"].lower()
        assert read_execution(result) == "refused"

    def test_pending_request_on_session_end_is_refused(self):
        from mcp_client import _ToolRequest
        from outcome_utils import read_execution

        wrapper = self._make_wrapper()
        wrapper._queue = asyncio.Queue()
        req = _ToolRequest(name="tool1", args={})
        wrapper._queue.put_nowait(req)

        wrapper._drain_queue("MCP server 'test' session ended")

        outcome = req.future.result(timeout=1)
        assert outcome["success"] is False
        assert read_execution(outcome) == "refused"

    def test_cancelled_in_flight_call_may_have_run(self):
        """A dispatched call cancelled by closure is never reported as refused."""
        from outcome_utils import MCP_MAY_HAVE_RUN_TEXT, read_execution

        call_tool = AsyncMock(side_effect=asyncio.CancelledError())
        wrapper = self._connected_wrapper(call_tool)

        result = wrapper.call_tool("tool1", {})

        call_tool.assert_awaited_once()
        assert "closing" in result["error"]
        assert MCP_MAY_HAVE_RUN_TEXT in result["error"]
        assert read_execution(result) == "unknown"

    def test_connect_http_transport(self):
        session = _make_mock_session(tools=[_sdk_tool("http_tool")])
        read, write = AsyncMock(), AsyncMock()
        http_cm = MagicMock()
        http_cm.__aenter__ = AsyncMock(return_value=(read, write, None))
        http_cm.__aexit__ = AsyncMock(return_value=None)
        session_cm = MagicMock()
        session_cm.__aenter__ = AsyncMock(return_value=session)
        session_cm.__aexit__ = AsyncMock(return_value=None)

        cfg = {
            "name": "http_srv",
            "transport": "http",
            "url": "http://localhost:8080",
            "timeout": 5,
        }
        with patch("mcp_client.streamablehttp_client", return_value=http_cm):
            with patch("mcp_client.ClientSession", return_value=session_cm):
                wrapper = _SdkClientWrapper(cfg, self.loop)
                tools = wrapper.connect()

        assert wrapper.connected is True
        assert len(tools) == 1
        assert tools[0].name == "http_tool"

    def test_connect_sse_transport(self):
        session = _make_mock_session(tools=[_sdk_tool("sse_tool")])
        read, write = AsyncMock(), AsyncMock()
        sse_cm = MagicMock()
        sse_cm.__aenter__ = AsyncMock(return_value=(read, write))
        sse_cm.__aexit__ = AsyncMock(return_value=None)
        session_cm = MagicMock()
        session_cm.__aenter__ = AsyncMock(return_value=session)
        session_cm.__aexit__ = AsyncMock(return_value=None)

        cfg = {
            "name": "sse_srv",
            "transport": "sse",
            "url": "http://localhost:9090/sse",
            "timeout": 5,
        }
        with patch("mcp_client.sse_client", return_value=sse_cm):
            with patch("mcp_client.ClientSession", return_value=session_cm):
                wrapper = _SdkClientWrapper(cfg, self.loop)
                tools = wrapper.connect()

        assert wrapper.connected is True
        assert len(tools) == 1
        assert tools[0].name == "sse_tool"

    def test_close_disconnects(self):
        session = _make_mock_session()
        stdio_cm, session_cm = _make_stdio_patches(session)

        with patch("mcp_client.stdio_client", return_value=stdio_cm):
            with patch("mcp_client.ClientSession", return_value=session_cm):
                wrapper = self._make_wrapper()
                wrapper.connect()
                assert wrapper.connected is True
                wrapper.close()

        assert wrapper.connected is False

    def test_close_drains_queued_requests(self):
        """Requests queued but not yet processed must resolve on close."""
        import concurrent.futures as _cf
        from mcp_client import _ToolRequest

        session = _make_mock_session()
        block_event = asyncio.Event()

        async def _blocking_call(name, args):  # noqa: ARG001
            await block_event.wait()
            return MagicMock(isError=False, content=[])

        session.call_tool = _blocking_call
        stdio_cm, session_cm = _make_stdio_patches(session)

        with patch("mcp_client.stdio_client", return_value=stdio_cm):
            with patch("mcp_client.ClientSession", return_value=session_cm):
                wrapper = self._make_wrapper()
                wrapper.connect()

                # Inject a request directly into the queue
                pending_future = _cf.Future()
                req = _ToolRequest(name="tool2", args={}, future=pending_future)
                self.loop.call_soon_threadsafe(wrapper._queue.put_nowait, req)

                # Close; drain must resolve the pending future
                wrapper.close()

                result = pending_future.result(timeout=3)
                assert result["success"] is False

    def test_stop_loop_clears_state(self):
        """close_all() twice must not raise — _loop/_loop_thread cleared after first stop."""
        cfgs = [{"name": "srv", "transport": "stdio", "command": ["x"]}]
        mgr = MCPManager(cfgs)
        mgr._start_loop()
        # First stop
        mgr._stop_loop()
        assert mgr._loop is None
        assert mgr._loop_thread is None
        # Second stop must be a no-op
        mgr._stop_loop()  # should not raise

    def test_connect_initialize_failure(self):
        session = _make_mock_session()
        session.initialize = AsyncMock(side_effect=RuntimeError("init failed"))
        stdio_cm, session_cm = _make_stdio_patches(session)

        with patch("mcp_client.stdio_client", return_value=stdio_cm):
            with patch("mcp_client.ClientSession", return_value=session_cm):
                wrapper = self._make_wrapper()
                tools = wrapper.connect()

        assert wrapper.connected is False
        assert tools == []
        assert wrapper.last_error != ""

    def test_connect_list_tools_failure_after_init(self):
        session = _make_mock_session()
        session.initialize = AsyncMock()
        session.list_tools = AsyncMock(side_effect=RuntimeError("list_tools failed"))
        stdio_cm, session_cm = _make_stdio_patches(session)

        with patch("mcp_client.stdio_client", return_value=stdio_cm):
            with patch("mcp_client.ClientSession", return_value=session_cm):
                wrapper = self._make_wrapper()
                tools = wrapper.connect()

        assert wrapper.connected is False
        assert tools == []
        assert wrapper.last_error != ""

    def test_pagination_page_limit(self):
        # 9 tools/page × 51 pages = 459 total < _MAX_TOOLS (500), so _MAX_TOOL_PAGES fires first
        pages = []
        for i in range(51):
            page = MagicMock()
            page.tools = [_sdk_tool(f"t{i}_{j}") for j in range(9)]
            page.nextCursor = f"cursor{i}" if i < 50 else None
            pages.append(page)

        session = MagicMock()
        session.initialize = AsyncMock()
        session.list_tools = AsyncMock(side_effect=pages)
        stdio_cm, session_cm = _make_stdio_patches(session)

        with patch("mcp_client.stdio_client", return_value=stdio_cm):
            with patch("mcp_client.ClientSession", return_value=session_cm):
                wrapper = self._make_wrapper()
                tools = wrapper.connect()

        assert wrapper.connected is False
        assert tools == []
        assert wrapper.last_error != ""

    def test_connect_unknown_transport(self):
        cfg = {"name": "test", "transport": "ws", "url": "ws://localhost", "timeout": 5}
        wrapper = self._make_wrapper(cfg=cfg)
        tools = wrapper.connect()

        assert wrapper.connected is False
        assert tools == []
        assert "ws" in wrapper.last_error


# ---------------------------------------------------------------------------
# TestMCPManager
# ---------------------------------------------------------------------------


class TestVerifyTokenPersisted:
    """Token verification must fail closed, never report success without a token."""

    def _mgr(self):
        return MCPManager([{"name": "srv", "transport": "http", "url": "https://x"}])

    def test_missing_tokens_dir_is_an_error(self):
        mgr = self._mgr()
        mgr._mcp_tokens_dir = None
        result = mgr._verify_token_persisted("srv", True)
        assert result is not None
        assert result["success"] is False

    def test_existing_token_file_passes(self, tmp_path):
        mgr = self._mgr()
        mgr._mcp_tokens_dir = tmp_path
        (tmp_path / "srv.json").write_text("{}")
        assert mgr._verify_token_persisted("srv", True) is None

    def test_missing_token_after_challenge_is_an_error(self, tmp_path):
        mgr = self._mgr()
        mgr._mcp_tokens_dir = tmp_path
        result = mgr._verify_token_persisted("srv", True)
        assert result is not None
        assert "/mcp auth srv" in result["error"]

    def test_missing_token_without_challenge_is_fine(self, tmp_path):
        """No 401 on probe means the server never wanted OAuth."""
        mgr = self._mgr()
        mgr._mcp_tokens_dir = tmp_path
        assert mgr._verify_token_persisted("srv", False) is None


class TestMCPManager:
    def test_connect_disabled_servers_skipped(self):
        cfgs = [
            {
                "name": "active",
                "transport": "stdio",
                "command": ["echo"],
                "enabled": True,
            },
            {
                "name": "off",
                "transport": "stdio",
                "command": ["echo"],
                "enabled": False,
            },
        ]
        mgr = MCPManager(cfgs)
        connected: list = []
        mgr._connect_server = lambda name, cfg: connected.append(name)  # type: ignore[method-assign]
        mgr.connect_all()
        assert "active" in connected
        assert "off" not in connected

    def test_has_tool_after_register(self):
        mgr = MCPManager([{"name": "srv", "transport": "stdio", "command": ["x"]}])
        mgr._tool_to_server["my_tool"] = "srv"
        assert mgr.has_tool("my_tool")
        assert not mgr.has_tool("unknown_tool")

    def test_call_tool_unknown(self):
        mgr = MCPManager([])
        mgr._start_loop()
        result = mgr.call_tool("no_such_tool", {})
        assert result["success"] is False
        assert "not found" in result["error"]
        mgr._stop_loop()

    def test_call_tool_no_wrapper(self):
        mgr = MCPManager([{"name": "srv", "transport": "stdio", "command": ["x"]}])
        mgr._start_loop()
        mgr._tool_to_server["tool1"] = "srv"
        # No wrapper in _wrappers
        result = mgr.call_tool("tool1", {})
        assert result["success"] is False
        assert "not connected" in result["error"]
        mgr._stop_loop()

    def test_call_tool_delegates_to_wrapper(self):
        mgr = MCPManager([{"name": "srv", "transport": "stdio", "command": ["x"]}])
        mgr._start_loop()
        mock_wrapper = MagicMock()
        mock_wrapper.call_tool.return_value = _tool_outcome(
            output="result", success=True
        )
        mgr._wrappers["srv"] = mock_wrapper
        mgr._tool_to_server["tool1"] = "srv"

        result = mgr.call_tool("tool1", {"key": "val"})
        mock_wrapper.call_tool.assert_called_once_with(
            "tool1", {"key": "val"}, owner=None, cancel_event=None,
        )
        assert result["success"] is True
        assert result["output"] == "result"
        mgr._stop_loop()

    def test_get_tools(self):
        mgr = MCPManager([{"name": "a", "transport": "stdio", "command": ["x"]}])
        mock_wrapper = MagicMock()
        mock_wrapper.tools = _sdk_tools_to_registry(
            "a", [_sdk_tool("t1"), _sdk_tool("t2")]
        )
        mgr._wrappers["a"] = mock_wrapper

        tools = mgr.get_tools()
        assert len(tools) == 2
        assert tools[0].name == "t1"

    def test_set_enabled_false(self):
        cfgs = [
            {"name": "srv", "transport": "stdio", "command": ["x"], "enabled": True}
        ]
        mgr = MCPManager(cfgs)
        result = mgr.set_enabled("srv", False)
        assert result is True
        assert mgr._enabled["srv"] is False

    def test_set_enabled_unknown_server(self):
        mgr = MCPManager([])
        result = mgr.set_enabled("nonexistent", True)
        assert result is False

    def test_set_enabled_off_closes_wrapper_and_removes_tools(self):
        cfgs = [{"name": "srv", "transport": "stdio", "command": ["x"]}]
        mgr = MCPManager(cfgs)
        mock_wrapper = MagicMock()
        mgr._wrappers["srv"] = mock_wrapper
        mgr._tool_to_server["tool1"] = "srv"

        mgr.set_enabled("srv", False)

        mock_wrapper.close.assert_called_once()
        assert "tool1" not in mgr._tool_to_server
        assert "srv" not in mgr._wrappers

    def test_close_all(self):
        cfgs = [{"name": "srv", "transport": "stdio", "command": ["x"]}]
        mgr = MCPManager(cfgs)
        mock_wrapper = MagicMock()
        mock_wrapper._queue = None
        mock_wrapper._task = None
        mgr._wrappers["srv"] = mock_wrapper
        mgr._tool_to_server["t1"] = "srv"

        mgr.close_all()

        assert mock_wrapper.connected is False
        assert len(mgr._wrappers) == 0
        assert len(mgr._tool_to_server) == 0

    def test_tool_name_conflict_keeps_first(self):
        cfgs = [
            {"name": "a", "transport": "stdio", "command": ["x"]},
            {"name": "b", "transport": "stdio", "command": ["y"]},
        ]
        mgr = MCPManager(cfgs)
        mgr._start_loop()

        tool_a = _sdk_tool("shared_tool")
        tool_b = _sdk_tool("shared_tool")
        session_a = _make_mock_session(tools=[tool_a])
        session_b = _make_mock_session(tools=[tool_b])
        stdio_cm_a, session_cm_a = _make_stdio_patches(session_a)
        stdio_cm_b, session_cm_b = _make_stdio_patches(session_b)

        call_count = 0

        def _stdio_factory(params):  # noqa: ARG001
            nonlocal call_count
            call_count += 1
            return stdio_cm_a if call_count == 1 else stdio_cm_b

        session_call_count = 0

        def _session_factory(r, w):  # noqa: ARG001
            nonlocal session_call_count
            session_call_count += 1
            return session_cm_a if session_call_count == 1 else session_cm_b

        with patch("mcp_client.stdio_client", side_effect=_stdio_factory):
            with patch("mcp_client.ClientSession", side_effect=_session_factory):
                mgr._connect_server("a", cfgs[0])
                mgr._connect_server("b", cfgs[1])

        # First server wins
        assert mgr._tool_to_server["shared_tool"] == "a"
        mgr.close_all()

    def test_list_servers_mixed_states(self):
        cfgs = [
            {
                "name": "active_srv",
                "transport": "stdio",
                "command": ["x"],
                "enabled": True,
            },
            {
                "name": "off_srv",
                "transport": "http",
                "url": "http://x",
                "enabled": False,
            },
            {
                "name": "error_srv",
                "transport": "stdio",
                "command": ["x"],
                "enabled": True,
            },
        ]
        mgr = MCPManager(cfgs)
        active_wrapper = MagicMock()
        active_wrapper.connected = True
        active_wrapper.needs_auth = False
        active_wrapper.tools = []
        active_wrapper.last_error = ""
        mgr._wrappers["active_srv"] = active_wrapper

        error_wrapper = MagicMock()
        error_wrapper.connected = False
        error_wrapper.needs_auth = False
        error_wrapper.tools = []
        error_wrapper.last_error = "failed"
        mgr._wrappers["error_srv"] = error_wrapper

        servers = mgr.list_servers()
        by_name = {s["name"]: s for s in servers}
        assert by_name["active_srv"]["status"] == "active"
        assert by_name["off_srv"]["status"] == "off"
        assert by_name["error_srv"]["status"] == "error"

    def test_get_server_info_found(self):
        cfgs = [{"name": "srv", "transport": "stdio", "command": ["x"], "timeout": 10}]
        mgr = MCPManager(cfgs)
        mock_wrapper = MagicMock()
        mock_wrapper.connected = True
        mock_wrapper.needs_auth = False
        mock_wrapper.tools = []
        mock_wrapper.last_error = ""
        mgr._wrappers["srv"] = mock_wrapper

        info = mgr.get_server_info("srv")
        assert info is not None
        assert info["name"] == "srv"
        assert info["status"] == "active"
        assert info["timeout"] == 10

    def test_get_server_info_not_found(self):
        mgr = MCPManager([])
        assert mgr.get_server_info("unknown") is None

    def test_set_enabled_true_concurrent_idempotent(self):
        """Concurrent set_enabled(True) must not spawn two wrappers."""
        import threading

        cfgs = [{"name": "srv", "transport": "stdio", "command": ["x"]}]
        mgr = MCPManager(cfgs)
        mgr._start_loop()

        connected_calls = []

        def _fake_connect(name, cfg):  # noqa: ARG001
            import time

            time.sleep(0.05)  # simulate slow connect
            connected_calls.append(name)
            with mgr._lock:
                mgr._wrappers[name] = MagicMock()

        mgr._connect_server = _fake_connect  # type: ignore[method-assign]

        threads = [
            threading.Thread(target=mgr.set_enabled, args=("srv", True))
            for _ in range(5)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert len(connected_calls) == 1, (
            f"Expected 1 connect, got {len(connected_calls)}"
        )
        mgr._stop_loop()

    def test_set_enabled_true_reconnects_failed_wrapper(self):
        """set_enabled(True) on a failed (connected=False) wrapper should reconnect."""
        cfgs = [{"name": "srv", "transport": "stdio", "command": ["x"]}]
        mgr = MCPManager(cfgs)
        mgr._start_loop()

        connect_calls = []

        def _fake_connect(name, cfg):  # noqa: ARG001
            connect_calls.append(name)
            with mgr._lock:
                mock_w = MagicMock()
                mock_w.connected = True
                mgr._wrappers[name] = mock_w

        mgr._connect_server = _fake_connect  # type: ignore[method-assign]

        # Install a failed (connected=False) wrapper
        failed_wrapper = MagicMock()
        failed_wrapper.connected = False
        mgr._wrappers["srv"] = failed_wrapper

        # set_enabled(True) should reconnect despite wrapper being present
        result = mgr.set_enabled("srv", True)

        assert result is True
        assert len(connect_calls) == 1
        mgr._stop_loop()

    def test_call_tool_loop_not_running_returns_error(self):
        """call_tool must fail fast if event loop is not running."""
        mgr = MCPManager([{"name": "srv", "transport": "stdio", "command": ["x"]}])
        # Do not start the loop
        mgr._tool_to_server["tool1"] = "srv"
        result = mgr.call_tool("tool1", {})
        assert result["success"] is False
        assert "loop" in result["error"].lower()

    def test_list_servers_transport_labels(self):
        cfgs = [
            {"name": "stdio_srv", "transport": "stdio", "command": ["x"]},
            {"name": "http_srv", "transport": "http", "url": "http://x"},
            {"name": "sse_srv", "transport": "sse", "url": "http://x/sse"},
        ]
        mgr = MCPManager(cfgs)
        servers = mgr.list_servers()
        by_name = {s["name"]: s for s in servers}
        assert by_name["stdio_srv"]["transport"] == "stdio"
        assert by_name["http_srv"]["transport"] == "web"
        assert by_name["sse_srv"]["transport"] == "web"

    def test_start_loop_idempotent(self):
        import time

        cfgs = [{"name": "srv", "transport": "stdio", "command": ["x"]}]
        mgr = MCPManager(cfgs)
        mgr._start_loop()
        assert mgr._loop is not None
        deadline = time.time() + 2
        while not mgr._loop.is_running() and time.time() < deadline:
            time.sleep(0.01)
        assert mgr._loop.is_running()

        first_loop = mgr._loop
        first_thread = mgr._loop_thread

        mgr._start_loop()  # second call — must be a no-op

        try:
            assert mgr._loop is first_loop
            assert mgr._loop_thread is first_thread
        finally:
            mgr._stop_loop()

    def test_get_server_info_disabled(self):
        cfgs = [
            {"name": "srv", "transport": "stdio", "command": ["x"], "enabled": False}
        ]
        mgr = MCPManager(cfgs)
        info = mgr.get_server_info("srv")
        assert info is not None
        assert info["status"] == "off"

    def test_get_server_info_error_state(self):
        cfgs = [
            {"name": "srv", "transport": "stdio", "command": ["x"], "enabled": True}
        ]
        mgr = MCPManager(cfgs)
        error_wrapper = MagicMock()
        error_wrapper.connected = False
        error_wrapper.needs_auth = False
        error_wrapper.tools = []
        error_wrapper.last_error = "connection refused"
        mgr._wrappers["srv"] = error_wrapper

        info = mgr.get_server_info("srv")
        assert info is not None
        assert info["status"] == "error"

    def test_set_enabled_true_already_connected(self):
        cfgs = [{"name": "srv", "transport": "stdio", "command": ["x"]}]
        mgr = MCPManager(cfgs)
        connected_wrapper = MagicMock()
        connected_wrapper.connected = True
        mgr._wrappers["srv"] = connected_wrapper

        connect_calls: list = []
        mgr._connect_server = lambda name, cfg: connect_calls.append(name)  # type: ignore[method-assign]

        result = mgr.set_enabled("srv", True)

        assert result is True
        assert connect_calls == []


# ---------------------------------------------------------------------------
# TestAtomicRegistration — re-registration replaces state without leftovers
# ---------------------------------------------------------------------------


class TestAtomicRegistration:
    """Re-registration must atomically replace the previous registration.

    Covers the production re-auth defect: every ``/mcp auth`` re-registered
    a server whose tool names were already in ``_tool_to_server``, producing
    ~14 duplicate "tool name conflict" warnings per flow, and re-connecting
    an already-registered server leaked the replaced wrapper's session task.
    """

    def test_register_wrapper_same_server_reregistration_no_conflicts(self, caplog):
        """Re-registering a server's own tools must not warn or duplicate."""
        mgr = MCPManager([{"name": "srv", "transport": "stdio", "command": ["x"]}])
        # Simulate the 14-tool google-workspace re-auth: the server's tools
        # are already mapped from a previous registration.
        tool_names = [f"tool_{i:02d}" for i in range(14)]
        for tool_name in tool_names:
            mgr._tool_to_server[tool_name] = "srv"

        new_wrapper = MagicMock()
        new_wrapper.tools = _sdk_tools_to_registry("srv", [_sdk_tool(n) for n in tool_names])

        with caplog.at_level(logging.WARNING, logger="mcp_client"):
            mgr._register_wrapper("srv", new_wrapper)

        conflict_warnings = [
            r for r in caplog.records if "tool name conflict" in r.message
        ]
        assert conflict_warnings == []
        assert set(mgr._tool_to_server) == set(tool_names)
        assert all(v == "srv" for v in mgr._tool_to_server.values())
        assert mgr._wrappers["srv"] is new_wrapper

    def test_register_wrapper_closes_replaced_wrapper(self):
        """The previous wrapper for the name must be closed on replacement."""
        mgr = MCPManager([{"name": "srv", "transport": "stdio", "command": ["x"]}])
        old_wrapper = MagicMock()
        mgr._wrappers["srv"] = old_wrapper

        new_wrapper = MagicMock()
        new_wrapper.tools = []
        mgr._register_wrapper("srv", new_wrapper)

        old_wrapper.close.assert_called_once()
        assert mgr._wrappers["srv"] is new_wrapper

    def test_register_wrapper_different_server_conflict_still_warns(self, caplog):
        """A tool name claimed by a different server must still warn."""
        mgr = MCPManager(
            [
                {"name": "a", "transport": "stdio", "command": ["x"]},
                {"name": "b", "transport": "stdio", "command": ["y"]},
            ]
        )
        mgr._tool_to_server["shared_tool"] = "a"

        new_wrapper = MagicMock()
        new_wrapper.tools = _sdk_tools_to_registry("b", [_sdk_tool("shared_tool")])

        with caplog.at_level(logging.WARNING, logger="mcp_client"):
            mgr._register_wrapper("b", new_wrapper)

        conflict_warnings = [
            r for r in caplog.records if "tool name conflict" in r.message
        ]
        assert len(conflict_warnings) == 1
        assert "shared_tool" in conflict_warnings[0].getMessage()
        # First server keeps the claim.
        assert mgr._tool_to_server["shared_tool"] == "a"

    def test_connect_server_same_server_reregistration_no_conflicts(self, caplog):
        """Reconnecting an already-mapped server must not warn or duplicate."""
        cfg = {"name": "srv", "transport": "stdio", "command": ["echo", "hi"]}
        mgr = MCPManager([cfg])
        mgr._start_loop()
        try:
            # The server's tools are already mapped from a previous
            # registration (e.g. needs_auth session death left them behind).
            tool_names = [f"tool_{i:02d}" for i in range(14)]
            for tool_name in tool_names:
                mgr._tool_to_server[tool_name] = "srv"
            stale_wrapper = MagicMock()
            mgr._wrappers["srv"] = stale_wrapper

            session = _make_mock_session(
                tools=[_sdk_tool(n) for n in tool_names]
            )
            stdio_cm, session_cm = _make_stdio_patches(session)

            with caplog.at_level(logging.WARNING, logger="mcp_client"):
                with patch("mcp_client.stdio_client", return_value=stdio_cm):
                    with patch("mcp_client.ClientSession", return_value=session_cm):
                        mgr._connect_server("srv", cfg)

            conflict_warnings = [
                r for r in caplog.records if "tool name conflict" in r.message
            ]
            assert conflict_warnings == []
            assert set(mgr._tool_to_server) == set(tool_names)
            assert all(v == "srv" for v in mgr._tool_to_server.values())
            assert mgr._wrappers["srv"] is not stale_wrapper
        finally:
            mgr.close_all()

    def test_connect_server_closes_replaced_wrapper(self):
        """_connect_server must close the wrapper it replaces (no task leak)."""
        cfg = {"name": "srv", "transport": "stdio", "command": ["echo", "hi"]}
        mgr = MCPManager([cfg])
        mgr._start_loop()
        try:
            old_wrapper = MagicMock()
            mgr._wrappers["srv"] = old_wrapper

            sdk_tool = _sdk_tool("tool1", "Tool 1")
            session = _make_mock_session(tools=[sdk_tool])
            stdio_cm, session_cm = _make_stdio_patches(session)

            with patch("mcp_client.stdio_client", return_value=stdio_cm):
                with patch("mcp_client.ClientSession", return_value=session_cm):
                    mgr._connect_server("srv", cfg)

            old_wrapper.close.assert_called_once()
            assert mgr._wrappers["srv"] is not old_wrapper
            assert mgr._wrappers["srv"].connected is True
            assert mgr._tool_to_server["tool1"] == "srv"
        finally:
            mgr.close_all()


# ---------------------------------------------------------------------------
# Test MCP OAuth integration
# ---------------------------------------------------------------------------


class TestMCPOAuthIntegration:
    def setup_method(self):
        self.loop, self.thread = _start_test_loop()

    def teardown_method(self):
        _stop_test_loop(self.loop, self.thread)

    def _oauth_cfg(self, tmp_path):
        cert_path = tmp_path / "cert.pem"
        key_path = tmp_path / "key.pem"
        cert_path.write_text("cert")
        key_path.write_text("key")
        return {
            "client_id": "client1",
            "client_secret": "secret1",
            "redirect_uri": "https://localhost/cb",
            "scope": "tools",
            "callback_port": 8123,
            "callback_bind": "127.0.0.1",
            "cert_path": str(cert_path),
            "key_path": str(key_path),
        }

    def test_oauth_server_without_token_needs_auth(self, tmp_path):
        """An HTTP server configured for OAuth but lacking tokens stays in needs_auth."""
        mcp_tokens_dir = tmp_path / "tokens"
        mcp_tokens_dir.mkdir()
        oauth = self._oauth_cfg(tmp_path)
        cfgs = [
            {
                "name": "oauth_srv",
                "transport": "http",
                "url": "http://localhost:8080",
                "oauth": oauth,
            },
        ]
        mgr = MCPManager(cfgs, mcp_tokens_dir=mcp_tokens_dir)
        mgr._start_loop()

        with patch("mcp_client.streamablehttp_client") as mock_http:
            mock_http.return_value.__aenter__ = AsyncMock()
            mock_http.return_value.__aexit__ = AsyncMock()
            mgr.connect_all()

        servers = mgr.list_servers()
        by_name = {s["name"]: s for s in servers}
        assert by_name["oauth_srv"]["status"] == "needs_auth"
        mock_http.return_value.__aenter__.assert_not_awaited()
        mgr.close_all()

    def test_oauth_server_with_valid_token_connects(self, tmp_path):
        """A valid stored token lets the HTTP OAuth server connect normally."""
        mcp_tokens_dir = tmp_path / "tokens"
        mcp_tokens_dir.mkdir()
        (mcp_tokens_dir / "oauth_srv.json").write_text(
            '{"access_token": "tok", "token_type": "Bearer"}'
        )
        oauth = self._oauth_cfg(tmp_path)
        cfgs = [
            {
                "name": "oauth_srv",
                "transport": "http",
                "url": "http://localhost:8080",
                "timeout": 5,
                "oauth": oauth,
            },
        ]

        session = _make_mock_session(tools=[_sdk_tool("oauth_tool")])
        read, write = AsyncMock(), AsyncMock()
        http_cm = MagicMock()
        http_cm.__aenter__ = AsyncMock(return_value=(read, write, None))
        http_cm.__aexit__ = AsyncMock(return_value=None)
        session_cm = MagicMock()
        session_cm.__aenter__ = AsyncMock(return_value=session)
        session_cm.__aexit__ = AsyncMock(return_value=None)

        mgr = MCPManager(cfgs, mcp_tokens_dir=mcp_tokens_dir)
        mgr._start_loop()

        with patch.object(
            mcp_client, "streamablehttp_client", return_value=http_cm
        ) as mock_http:
            with patch("mcp_client.ClientSession", return_value=session_cm):
                mgr.connect_all()

        servers = mgr.list_servers()
        by_name = {s["name"]: s for s in servers}
        assert by_name["oauth_srv"]["status"] == "active"
        assert by_name["oauth_srv"]["tool_count"] == 1
        # provider passed as auth= keyword
        _, kwargs = mock_http.call_args
        assert kwargs.get("auth") is not None
        mgr.close_all()

    def test_concurrent_oauth_flow_rejected(self, tmp_path):
        """Only one interactive OAuth flow may run at a time."""
        mcp_tokens_dir = tmp_path / "tokens"
        mcp_tokens_dir.mkdir()
        oauth = self._oauth_cfg(tmp_path)
        cfgs = [
            {"name": "server1", "transport": "http", "url": "http://x", "oauth": oauth},
            {"name": "server2", "transport": "http", "url": "http://y", "oauth": oauth},
        ]

        mgr = MCPManager(cfgs, mcp_tokens_dir=mcp_tokens_dir)
        mgr._start_loop()

        self._oauth_flow_started = threading.Event()
        self._oauth_flow_release = threading.Event()

        async def _slow_flow(*args, **kwargs):  # noqa: ARG001
            self._oauth_flow_started.set()
            # Block until the test signals release, so the first flow stays
            # "in progress" while we assert the second is rejected.
            for _ in range(100):
                if self._oauth_flow_release.is_set():
                    break
                await asyncio.sleep(0.05)
            return {"success": True}

        with patch.object(mgr, "_run_oauth_flow", side_effect=_slow_flow):
            first_thread = threading.Thread(
                target=mgr.start_oauth_flow, args=("server1", None), daemon=True
            )
            first_thread.start()
            assert self._oauth_flow_started.wait(timeout=2)

            result = mgr.start_oauth_flow("server2", None)
            assert result["success"] is False
            assert "already in progress" in result["error"].lower()

            # Release the first flow so it can complete and free the lock.
            self._oauth_flow_release.set()
            first_thread.join(timeout=2)

        mgr.close_all()

    def test_needs_auth_in_list_servers(self, tmp_path):
        """list_servers returns the needs_auth status for OAuth servers."""
        mcp_tokens_dir = tmp_path / "tokens"
        mcp_tokens_dir.mkdir()
        oauth = self._oauth_cfg(tmp_path)
        cfgs = [
            {
                "name": "oauth_srv",
                "transport": "http",
                "url": "http://localhost:8080",
                "oauth": oauth,
            },
        ]
        mgr = MCPManager(cfgs, mcp_tokens_dir=mcp_tokens_dir)
        mgr._start_loop()

        with patch("mcp_client.streamablehttp_client") as mock_http:
            mock_http.return_value.__aenter__ = AsyncMock()
            mock_http.return_value.__aexit__ = AsyncMock()
            mgr.connect_all()

        servers = mgr.list_servers()
        assert any(s["status"] == "needs_auth" for s in servers)
        mgr.close_all()

    def test_oauth_flow_success_keeps_session_alive(self, tmp_path):
        """A successful start_oauth_flow keeps the session runner alive and callable."""
        mcp_tokens_dir = tmp_path / "tokens"
        mcp_tokens_dir.mkdir()
        (mcp_tokens_dir / "oauth_srv.json").write_text(
            '{"access_token": "tok", "token_type": "Bearer"}'
        )
        oauth = self._oauth_cfg(tmp_path)
        cfgs = [
            {
                "name": "oauth_srv",
                "transport": "http",
                "url": "http://localhost:8080",
                "timeout": 5,
                "oauth": oauth,
            },
        ]

        session = _make_mock_session(tools=[_sdk_tool("oauth_tool")])
        session.call_tool = AsyncMock(
            return_value=_make_result([_text_item("oauth result")])
        )
        read, write = AsyncMock(), AsyncMock()
        http_cm = MagicMock()
        http_cm.__aenter__ = AsyncMock(return_value=(read, write, None))
        http_cm.__aexit__ = AsyncMock(return_value=None)
        session_cm = MagicMock()
        session_cm.__aenter__ = AsyncMock(return_value=session)
        session_cm.__aexit__ = AsyncMock(return_value=None)

        mgr = MCPManager(cfgs, mcp_tokens_dir=mcp_tokens_dir)
        mgr._start_loop()

        mock_provider = MagicMock()
        with patch.object(
            mcp_client, "streamablehttp_client", return_value=http_cm
        ) as mock_http:
            with patch("mcp_client.ClientSession", return_value=session_cm):
                with patch(
                    "mcp_oauth.CallbackServer.start", new_callable=AsyncMock
                ):
                    with patch(
                        "mcp_oauth.CallbackServer.stop", new_callable=AsyncMock
                    ):
                        with patch(
                            "mcp_oauth.OAuthProviderFactory.build",
                            return_value=mock_provider,
                        ):
                            result = mgr.start_oauth_flow("oauth_srv", None)

        assert result["success"] is True

        wrapper = mgr._wrappers.get("oauth_srv")
        assert wrapper is not None
        assert wrapper.connected is True
        assert wrapper._task is not None
        assert not wrapper._task.done(), "Session runner must still be alive after flow"
        assert len(wrapper.tools) == 1
        assert wrapper.tools[0].name == "oauth_tool"

        # provider passed as auth= keyword
        _, kwargs = mock_http.call_args
        assert kwargs.get("auth") is mock_provider

        # The live session must still be able to serve tool calls.
        tool_result = mgr.call_tool("oauth_tool", {})
        assert tool_result["success"] is True
        assert "oauth result" in tool_result["output"]

        mgr.close_all()

    def test_prepare_oauth_provider_non_interactive_redirect_resolves_ready(
        self, tmp_path: Path
    ) -> None:
        """Non-interactive redirect with a stored token marks needs_auth and resolves ready."""
        import asyncio

        mcp_tokens_dir = tmp_path / "tokens"
        mcp_tokens_dir.mkdir()
        (mcp_tokens_dir / "oauth_srv.json").write_text(
            json.dumps({"access_token": "expired_tok", "token_type": "Bearer"}),
            encoding="utf-8",
        )

        cert_path, key_path = _make_self_signed_cert(tmp_path)
        cfg = {
            "name": "oauth_srv",
            "transport": "http",
            "url": "http://localhost:8080",
            "timeout": 5,
            "oauth": {
                "client_id": "client1",
                "client_secret": "secret1",
                "redirect_uri": "https://localhost/cb",
                "scope": "tools",
                "callback_port": 0,
                "callback_bind": "127.0.0.1",
                "cert_path": cert_path,
                "key_path": key_path,
            },
        }

        loop = asyncio.new_event_loop()
        wrapper = _SdkClientWrapper(cfg, loop)
        wrapper._mcp_tokens_dir = mcp_tokens_dir
        wrapper._tg_iface = None

        async def _prepare() -> None:
            await wrapper._prepare_oauth_provider(cfg["oauth"])

        loop.run_until_complete(_prepare())
        provider = wrapper._oauth_provider
        assert provider is not None
        redirect_handler = provider.context.redirect_handler
        assert redirect_handler is not None

        # Simulate the SDK calling redirect_handler with no Telegram context.
        async def _simulate_redirect() -> None:
            with pytest.raises(RuntimeError, match="non-interactive OAuth redirect"):
                await redirect_handler("https://example.com?state=abc123")

        loop.run_until_complete(_simulate_redirect())
        loop.close()

        assert wrapper.needs_auth is True
        assert wrapper._ready_future.done() is True
        # The ready future should resolve to an empty tool list.
        assert wrapper._ready_future.result() == []

    def test_session_runner_non_interactive_redirect_sets_needs_auth_no_error(
        self,
        tmp_path: Path,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """_session_runner logs INFO, not ERROR, when the SDK aborts for needs_auth."""
        import asyncio
        import logging

        mcp_tokens_dir = tmp_path / "tokens"
        mcp_tokens_dir.mkdir()
        (mcp_tokens_dir / "google-workspace.json").write_text(
            json.dumps({"access_token": "expired_tok", "token_type": "Bearer"}),
            encoding="utf-8",
        )

        cert_path, key_path = _make_self_signed_cert(tmp_path)
        cfg = {
            "name": "google-workspace",
            "transport": "http",
            "url": "http://localhost:8080",
            "timeout": 5,
            "oauth": {
                "client_id": "client1",
                "client_secret": "secret1",
                "redirect_uri": "https://localhost/cb",
                "scope": "tools",
                "callback_port": 0,
                "callback_bind": "127.0.0.1",
                "cert_path": cert_path,
                "key_path": key_path,
            },
        }

        loop = asyncio.new_event_loop()
        wrapper = _SdkClientWrapper(cfg, loop)
        wrapper._mcp_tokens_dir = mcp_tokens_dir
        wrapper._tg_iface = None

        async def _prepare() -> None:
            await wrapper._prepare_oauth_provider(cfg["oauth"])

        loop.run_until_complete(_prepare())
        provider = wrapper._oauth_provider
        assert provider is not None
        redirect_handler = provider.context.redirect_handler
        assert redirect_handler is not None

        class _FailingHttpClient:
            """Fake async context manager that triggers the non-interactive
            redirect handler inside __aenter__, then raises to abort the session.
            """

            def __init__(self, _url: str, **kwargs) -> None:  # noqa: ARG002
                pass

            async def __aenter__(self) -> tuple[None, None, None]:
                await redirect_handler("https://example.com/auth?state=abc123")
                raise RuntimeError("simulated SDK abort after non-interactive redirect")

            async def __aexit__(self, *_exc_info: object) -> bool:  # noqa: ANN001
                return False

        async def _run_session() -> None:
            with patch.object(mcp_client, "streamablehttp_client", _FailingHttpClient):
                await wrapper._session_runner()

        with caplog.at_level(logging.INFO, logger="mcp_client"):
            loop.run_until_complete(_run_session())
        loop.close()

        assert wrapper.needs_auth is True
        assert wrapper.connected is False
        assert wrapper.last_error == ""
        assert wrapper._ready_future.done() is True
        assert wrapper._ready_future.result() == []

        info_messages = [r.message for r in caplog.records if r.levelno == logging.INFO]
        error_messages = [r.message for r in caplog.records if r.levelno == logging.ERROR]
        assert any(
            "session ended (needs_auth)" in msg for msg in info_messages
        )
        assert not any(
            "google-workspace" in msg for msg in error_messages
        ), "needs_auth session must not produce ERROR logs for the server"

    def test_oauth_success_registers_non_interactive_provider(self, tmp_path):
        """D3: After OAuth flow, registered wrapper has non-interactive provider (no chat binding)."""
        mcp_tokens_dir = tmp_path / "tokens"
        mcp_tokens_dir.mkdir()
        (mcp_tokens_dir / "oauth_srv.json").write_text(
            '{"access_token": "tok", "token_type": "Bearer"}'
        )
        oauth = self._oauth_cfg(tmp_path)
        cfgs = [
            {
                "name": "oauth_srv",
                "transport": "http",
                "url": "http://localhost:8080",
                "timeout": 5,
                "oauth": oauth,
            },
        ]

        session = _make_mock_session(tools=[_sdk_tool("oauth_tool")])
        read, write = AsyncMock(), AsyncMock()
        http_cm = MagicMock()
        http_cm.__aenter__ = AsyncMock(return_value=(read, write, None))
        http_cm.__aexit__ = AsyncMock(return_value=None)
        session_cm = MagicMock()
        session_cm.__aenter__ = AsyncMock(return_value=session)
        session_cm.__aexit__ = AsyncMock(return_value=None)

        mgr = MCPManager(cfgs, mcp_tokens_dir=mcp_tokens_dir)
        mgr._start_loop()

        interactive_provider = MagicMock(name="interactive_provider")
        non_interactive_provider = MagicMock(name="non_interactive_provider")
        build_calls: list[dict] = []

        def _build_side_effect(*args, **kwargs):
            build_calls.append(kwargs.copy())
            return interactive_provider if "chat_id" in kwargs else non_interactive_provider

        with patch.object(mcp_client, "streamablehttp_client", return_value=http_cm):
            with patch("mcp_client.ClientSession", return_value=session_cm):
                with patch("mcp_oauth.CallbackServer.start", new_callable=AsyncMock):
                    with patch("mcp_oauth.CallbackServer.stop", new_callable=AsyncMock):
                        with patch(
                            "mcp_oauth.OAuthProviderFactory.build",
                            side_effect=_build_side_effect,
                        ):
                            result = mgr.start_oauth_flow("oauth_srv", None)

        assert result["success"] is True

        # Two OAuthProviderFactory.build calls: interactive (chat_id kwarg present) and
        # non-interactive (_prepare_oauth_provider path: on_non_interactive kwarg, no chat_id).
        assert len(build_calls) == 2, f"Expected 2 build calls, got {len(build_calls)}"
        assert "chat_id" in build_calls[0], "First build must be the interactive call (chat_id kwarg present)"
        assert "on_non_interactive" in build_calls[1], "Second build must carry on_non_interactive callback"
        assert "chat_id" not in build_calls[1], "Non-interactive build must not carry chat_id"

        # Registered wrapper carries the non-interactive provider, not the chat-bound one.
        wrapper = mgr._wrappers.get("oauth_srv")
        assert wrapper is not None
        assert wrapper._oauth_provider is non_interactive_provider
        assert wrapper._interactive is False
        assert wrapper.connected is True
        assert wrapper._task is not None
        assert not wrapper._task.done(), "Registered session task must remain alive after flow"

        mgr.close_all()

    def test_oauth_flow_builds_both_providers_with_the_manager_registry(self, tmp_path):
        """Task 3.7: interactive and non-interactive providers share the masking registry."""
        from secret_masking import SecretRegistry

        mcp_tokens_dir = tmp_path / "tokens"
        mcp_tokens_dir.mkdir()
        (mcp_tokens_dir / "oauth_srv.json").write_text(
            '{"access_token": "synthetic-tok", "token_type": "Bearer"}'
        )
        cfgs = [{"name": "oauth_srv", "transport": "http", "url": "http://localhost:8080",
                 "timeout": 5, "oauth": self._oauth_cfg(tmp_path)}]
        session = _make_mock_session(tools=[_sdk_tool("oauth_tool")])
        http_cm = MagicMock()
        http_cm.__aenter__ = AsyncMock(return_value=(AsyncMock(), AsyncMock(), None))
        http_cm.__aexit__ = AsyncMock(return_value=None)
        session_cm = MagicMock()
        session_cm.__aenter__ = AsyncMock(return_value=session)
        session_cm.__aexit__ = AsyncMock(return_value=None)
        registry = SecretRegistry()
        mgr = MCPManager(cfgs, mcp_tokens_dir=mcp_tokens_dir, secret_registry=registry)
        mgr._start_loop()
        build_calls: list[dict] = []

        def _build(*_args, **kwargs):
            build_calls.append(kwargs.copy())
            return MagicMock(name="provider")

        try:
            with patch.object(mcp_client, "streamablehttp_client", return_value=http_cm):
                with patch("mcp_client.ClientSession", return_value=session_cm):
                    with patch("mcp_oauth.CallbackServer.start", new_callable=AsyncMock):
                        with patch("mcp_oauth.CallbackServer.stop", new_callable=AsyncMock):
                            with patch("mcp_oauth.OAuthProviderFactory.build", side_effect=_build):
                                assert mgr.start_oauth_flow("oauth_srv", None)["success"] is True
        finally:
            mgr.close_all()
        assert len(build_calls) == 2
        assert all(call["secret_registry"] is registry for call in build_calls)

    def test_oauth_interactive_session_cancelled_fresh_session_alive(self, tmp_path):
        """D3: Interactive session task is cancelled; fresh registered task stays alive."""
        mcp_tokens_dir = tmp_path / "tokens"
        mcp_tokens_dir.mkdir()
        (mcp_tokens_dir / "oauth_srv.json").write_text(
            '{"access_token": "tok", "token_type": "Bearer"}'
        )
        oauth = self._oauth_cfg(tmp_path)
        cfgs = [
            {
                "name": "oauth_srv",
                "transport": "http",
                "url": "http://localhost:8080",
                "timeout": 5,
                "oauth": oauth,
            },
        ]

        session = _make_mock_session(tools=[_sdk_tool("oauth_tool")])
        read, write = AsyncMock(), AsyncMock()
        http_cm = MagicMock()
        http_cm.__aenter__ = AsyncMock(return_value=(read, write, None))
        http_cm.__aexit__ = AsyncMock(return_value=None)
        session_cm = MagicMock()
        session_cm.__aenter__ = AsyncMock(return_value=session)
        session_cm.__aexit__ = AsyncMock(return_value=None)

        mgr = MCPManager(cfgs, mcp_tokens_dir=mcp_tokens_dir)
        mgr._start_loop()

        original_csr = _SdkClientWrapper.create_session_runner
        created_tasks: list[tuple] = []

        def _spy_csr(self_w: _SdkClientWrapper) -> asyncio.Task:
            task = original_csr(self_w)
            created_tasks.append((task, self_w._interactive))
            return task

        mock_provider = MagicMock()
        with patch.object(_SdkClientWrapper, "create_session_runner", _spy_csr):
            with patch.object(mcp_client, "streamablehttp_client", return_value=http_cm):
                with patch("mcp_client.ClientSession", return_value=session_cm):
                    with patch("mcp_oauth.CallbackServer.start", new_callable=AsyncMock):
                        with patch("mcp_oauth.CallbackServer.stop", new_callable=AsyncMock):
                            with patch(
                                "mcp_oauth.OAuthProviderFactory.build",
                                return_value=mock_provider,
                            ):
                                result = mgr.start_oauth_flow("oauth_srv", None)

        assert result["success"] is True

        # Two session runners must be created: interactive wrapper + fresh non-interactive wrapper.
        assert len(created_tasks) == 2, f"Expected 2 session runners, got {len(created_tasks)}"

        interactive_task, was_interactive = created_tasks[0]
        fresh_task_ref, was_fresh_interactive = created_tasks[1]

        assert was_interactive is True, "First runner must be the interactive wrapper"
        assert was_fresh_interactive is False, "Second runner must be the fresh non-interactive wrapper"

        # Interactive task is done (closed by flow before fresh wrapper is registered).
        assert interactive_task.done(), "Interactive session task must be done after flow completes"

        # Fresh task is alive — the finally block must NOT have cancelled it.
        assert not fresh_task_ref.done(), "Fresh session task must not be cancelled by the finally block"

        mgr.close_all()


# ---------------------------------------------------------------------------
# Bounded MCP tool requests (bound-mcp-tool-requests, tasks 1.x-3.x)
# ---------------------------------------------------------------------------


class _GatedSdk:
    """Fake SDK ``call_tool`` boundary controlled by barriers from the test thread.

    ``entered`` is set on each SDK entry; the call then waits for ``release``.
    With ``shielded=True`` the fake ignores local cancellation until released,
    modelling an SDK await that has not yet retired.
    """

    def __init__(self, loop: asyncio.AbstractEventLoop, *, shielded: bool = False) -> None:
        self._loop = loop
        self.shielded = shielded
        self.calls: list[str] = []
        self.entered = threading.Event()
        self.release_event = asyncio.Event()
        self.result = MagicMock(isError=False, content=[_text_item("done")])
        self.error: BaseException | None = None

    async def call_tool(self, name: str, args: dict) -> object:  # noqa: ARG002
        self.calls.append(name)
        self.entered.set()
        try:
            await self.release_event.wait()
        except asyncio.CancelledError:
            if not self.shielded:
                raise
            await self.release_event.wait()
            raise
        if self.error is not None:
            raise self.error
        return self.result

    def release(self) -> None:
        self._loop.call_soon_threadsafe(self.release_event.set)


def _wait_until(predicate, timeout: float = 3.0) -> bool:
    import time as _time

    end = _time.monotonic() + timeout
    while _time.monotonic() < end:
        if predicate():
            return True
        _time.sleep(0.01)
    return predicate()


class _BoundedFixture:
    """Shared loop + connected-wrapper setup for bounded-request tests."""

    def setup_method(self):
        self.loop, self.thread = _start_test_loop()
        self._wrappers: list[_SdkClientWrapper] = []
        self._threads: list[threading.Thread] = []
        self._sdks: list[_GatedSdk] = []

    def teardown_method(self):
        for sdk in self._sdks:
            sdk.release()
        for t in self._threads:
            t.join(timeout=3)
        tasks = [w._task for w in self._wrappers if w._task is not None]
        if tasks and self.loop.is_running():
            try:
                asyncio.run_coroutine_threadsafe(
                    mcp_client._cancel_and_wait(tasks), self.loop
                ).result(timeout=3)
            except Exception:
                pass
        _stop_test_loop(self.loop, self.thread)

    def _wrapper(
        self, *, max_pending: int = 4, timeout: float = 5, shielded: bool = False,
    ) -> tuple[_SdkClientWrapper, _GatedSdk]:
        sdk = _GatedSdk(self.loop, shielded=shielded)
        self._sdks.append(sdk)
        session = _make_mock_session()
        session.call_tool = sdk.call_tool
        stdio_cm, session_cm = _make_stdio_patches(session)
        cfg = {"name": "srv", "command": ["x"], "transport": "stdio", "timeout": 5}
        with patch("mcp_client.stdio_client", return_value=stdio_cm):
            with patch("mcp_client.ClientSession", return_value=session_cm):
                wrapper = _SdkClientWrapper(cfg, self.loop, max_pending=max_pending)
                self._wrappers.append(wrapper)
                wrapper.connect()
        assert wrapper.connected is True
        wrapper._timeout = timeout
        return wrapper, sdk

    def _call_in_thread(self, wrapper: _SdkClientWrapper, tool: str, **kwargs) -> dict:
        box: dict = {}

        def _run() -> None:
            box["result"] = wrapper.call_tool(tool, {}, **kwargs)

        t = threading.Thread(target=_run, daemon=True)
        self._threads.append(t)
        t.start()
        box["thread"] = t
        return box


class TestBoundedAdmission(_BoundedFixture):
    """Task 1.1: nonblocking finite reservation before posting to the loop."""

    def test_call_beyond_capacity_is_refused_promptly_without_sdk_call(self):
        import time as _time
        from outcome_utils import read_execution

        wrapper, sdk = self._wrapper(max_pending=1)
        self._call_in_thread(wrapper, "first")
        assert sdk.entered.wait(2)

        start = _time.monotonic()
        result = wrapper.call_tool("second", {})

        assert _time.monotonic() - start < 1.0
        assert result["success"] is False
        assert "capacity" in result["error"]
        assert read_execution(result) == "refused"
        assert sdk.calls == ["first"]

    def test_caller_timeout_keeps_reservation_while_sdk_await_exists(self):
        wrapper, sdk = self._wrapper(max_pending=1, timeout=0.3, shielded=True)
        first = wrapper.call_tool("first", {})  # caller budget expires in the SDK
        assert first["success"] is False

        second = wrapper.call_tool("second", {})

        assert "capacity" in second["error"]
        assert sdk.calls == ["first"]

    def test_retired_reservation_is_reusable_exactly_once(self):
        wrapper, sdk = self._wrapper(max_pending=1, timeout=0.3, shielded=True)
        wrapper.call_tool("first", {})
        sdk.release()
        assert _wait_until(lambda: wrapper.pending_requests == 0)
        sdk.release_event = asyncio.Event()  # next call holds the SDK again
        wrapper._timeout = 5
        sdk.entered.clear()

        self._call_in_thread(wrapper, "second")
        assert sdk.entered.wait(2)
        third = wrapper.call_tool("third", {})

        assert "capacity" in third["error"]
        assert sdk.calls == ["first", "second"]


class TestReservationRetirement(_BoundedFixture):
    """Task 1.2: reservations are returned exactly once on every retirement path."""

    def test_scheduling_failure_returns_reservation(self):
        wrapper, _sdk = self._wrapper(max_pending=1)
        real = wrapper._loop.call_soon_threadsafe
        calls = {"n": 0}

        def _flaky(cb, *args):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("loop closing")
            return real(cb, *args)

        with patch.object(wrapper._loop, "call_soon_threadsafe", side_effect=_flaky):
            refused = wrapper.call_tool("first", {})

        assert "closing" in refused["error"]
        assert wrapper.pending_requests == 0

    def test_withdrawn_queued_request_returns_reservation_when_skipped(self):
        wrapper, sdk = self._wrapper(max_pending=2, timeout=0.3, shielded=True)
        self._call_in_thread(wrapper, "slow")
        assert sdk.entered.wait(2)
        wrapper.call_tool("queued", {})  # budget expires while queued

        sdk.release()

        assert _wait_until(lambda: wrapper.pending_requests == 0)

    def test_disable_retires_queued_request_without_waiting_for_worker(self):
        from outcome_utils import read_execution

        cfg = {"name": "srv", "transport": "stdio", "command": ["x"]}
        mgr = MCPManager([cfg])
        wrapper, sdk = self._wrapper(max_pending=2, shielded=True)
        mgr._wrappers["srv"] = wrapper
        mgr._tool_to_server["t"] = "srv"
        self._call_in_thread(wrapper, "active")
        assert sdk.entered.wait(2)
        queued = self._call_in_thread(wrapper, "queued")
        assert _wait_until(lambda: wrapper.queue.qsize() == 1)

        mgr.set_enabled("srv", False)

        queued["thread"].join(timeout=2)
        assert read_execution(queued["result"]) == "refused"
        assert wrapper.pending_requests == 1  # the active SDK await still holds its slot
        sdk.release()
        assert _wait_until(lambda: wrapper.pending_requests == 0)
        assert sdk.calls == ["active"]

    def test_replacement_retires_old_wrapper_queued_request(self):
        from outcome_utils import read_execution

        mgr = MCPManager([{"name": "srv", "transport": "stdio", "command": ["x"]}])
        old, sdk = self._wrapper(max_pending=2, shielded=True)
        mgr._wrappers["srv"] = old
        self._call_in_thread(old, "active")
        assert sdk.entered.wait(2)
        queued = self._call_in_thread(old, "queued")
        assert _wait_until(lambda: old.queue.qsize() == 1)

        mgr._register_wrapper("srv", MagicMock(tools=[]))

        queued["thread"].join(timeout=2)
        assert read_execution(queued["result"]) == "refused"
        sdk.release()
        assert _wait_until(lambda: old.pending_requests == 0)

    def test_close_all_retires_queued_request_without_sentinel(self):
        from outcome_utils import read_execution

        mgr = MCPManager([{"name": "srv", "transport": "stdio", "command": ["x"]}])
        mgr._loop = self.loop  # share the test loop; close_all must not stop it
        wrapper, sdk = self._wrapper(max_pending=2, shielded=True)
        mgr._wrappers["srv"] = wrapper
        self._call_in_thread(wrapper, "active")
        assert sdk.entered.wait(2)
        queued = self._call_in_thread(wrapper, "queued")
        assert _wait_until(lambda: wrapper.queue.qsize() == 1)

        with patch.object(mgr, "_stop_loop"), patch.object(wrapper, "drain_task", return_value=None):
            mgr.close_all()

        queued["thread"].join(timeout=2)
        assert read_execution(queued["result"]) == "refused"


class TestSharedDeadline(_BoundedFixture):
    """Task 1.3: one monotonic budget covers queueing, handoff and the SDK await."""

    def test_expired_queued_request_is_never_handed_to_sdk(self):
        from outcome_utils import read_execution

        wrapper, sdk = self._wrapper(max_pending=2, timeout=0.3, shielded=True)
        self._call_in_thread(wrapper, "slow")
        assert sdk.entered.wait(2)

        queued = wrapper.call_tool("queued", {})
        sdk.release()
        assert _wait_until(lambda: wrapper.pending_requests == 0)

        assert read_execution(queued) == "refused"
        assert sdk.calls == ["slow"]

    def test_owner_cancel_while_queued_withdraws_promptly(self):
        import time as _time
        from outcome_utils import read_execution

        wrapper, sdk = self._wrapper(max_pending=2, timeout=5, shielded=True)
        self._call_in_thread(wrapper, "slow")
        assert sdk.entered.wait(2)
        cancel = threading.Event()
        queued = self._call_in_thread(wrapper, "queued", cancel_event=cancel)
        assert _wait_until(lambda: wrapper.queue.qsize() == 1)

        start = _time.monotonic()
        cancel.set()
        queued["thread"].join(timeout=2)

        assert _time.monotonic() - start < 1.0
        assert read_execution(queued["result"]) == "refused"
        sdk.release()
        assert _wait_until(lambda: wrapper.pending_requests == 0)
        assert sdk.calls == ["slow"]

    def test_local_sdk_await_is_bounded_by_remaining_budget(self):
        wrapper, sdk = self._wrapper(max_pending=1, timeout=0.3)

        result = wrapper.call_tool("hangs", {})

        assert result["success"] is False
        assert _wait_until(lambda: wrapper.pending_requests == 0, timeout=1.0)
        assert sdk.calls == ["hangs"]

    def test_next_sdk_call_waits_for_previous_local_await_to_retire(self):
        wrapper, sdk = self._wrapper(max_pending=2, timeout=0.3, shielded=True)
        wrapper.call_tool("first", {})  # caller gives up; SDK await still unretired
        wrapper._timeout = 5
        self._call_in_thread(wrapper, "second")
        assert _wait_until(lambda: wrapper.queue.qsize() == 1)

        _wait_until(lambda: False, timeout=0.2)
        assert sdk.calls == ["first"]
        sdk.release()
        assert _wait_until(lambda: sdk.calls == ["first", "second"])


class TestWithdrawOrCommit(_BoundedFixture):
    """Task 2.1: withdrawal and SDK handoff are decided once, in either order."""

    def _barrier_commit(self):
        """Patch the commit point so the test thread controls its timing."""
        reached, proceed = threading.Event(), threading.Event()
        original = mcp_client._ToolRequest.try_commit_handoff

        def _gated(req, admission_open):
            reached.set()
            proceed.wait(3)
            return original(req, admission_open)

        return reached, proceed, patch.object(
            mcp_client._ToolRequest, "try_commit_handoff", _gated
        )

    def test_withdrawal_before_commit_makes_no_sdk_call(self):
        from outcome_utils import read_execution

        wrapper, sdk = self._wrapper(timeout=5)
        cancel = threading.Event()
        reached, proceed, gate = self._barrier_commit()
        with gate:
            box = self._call_in_thread(wrapper, "t", cancel_event=cancel)
            assert reached.wait(2)
            cancel.set()
            box["thread"].join(timeout=2)  # caller withdraws while commit is held
            proceed.set()
            assert _wait_until(lambda: wrapper.pending_requests == 0)

        assert read_execution(box["result"]) == "refused"
        assert sdk.calls == []

    def test_commit_before_withdrawal_makes_one_sdk_call(self):
        from outcome_utils import MCP_MAY_HAVE_RUN_TEXT

        wrapper, sdk = self._wrapper(timeout=5)
        cancel = threading.Event()
        reached, proceed, gate = self._barrier_commit()
        with gate:
            box = self._call_in_thread(wrapper, "t", cancel_event=cancel)
            assert reached.wait(2)
            proceed.set()
            assert sdk.entered.wait(2)
            cancel.set()
            box["thread"].join(timeout=2)

        assert MCP_MAY_HAVE_RUN_TEXT in box["result"]["error"]
        assert sdk.calls == ["t"]

    def test_commit_after_budget_expiry_withdraws(self):
        import time as _time
        from outcome_utils import read_execution

        req = mcp_client._ToolRequest("t", {}, server="srv", deadline=_time.monotonic() - 1)

        assert req.try_commit_handoff(lambda: True) is False
        assert read_execution(req.future.result(timeout=1)) == "refused"

    def test_commit_with_closed_admission_withdraws(self):
        from outcome_utils import read_execution

        req = mcp_client._ToolRequest("t", {}, server="srv")

        assert req.try_commit_handoff(lambda: False) is False
        assert read_execution(req.future.result(timeout=1)) == "refused"


class TestSingleSettlement(_BoundedFixture):
    """Task 2.2: every request settles once; definitive replies win only if first."""

    @pytest.mark.parametrize("is_error", [False, True])
    def test_definitive_reply_before_budget_is_reported(self, is_error):
        from outcome_utils import read_execution

        wrapper, sdk = self._wrapper(timeout=5)
        sdk.result = MagicMock(isError=is_error, content=[_text_item("reply")])
        box = self._call_in_thread(wrapper, "t")
        assert sdk.entered.wait(2)
        sdk.release()
        box["thread"].join(timeout=2)

        assert box["result"]["success"] is (not is_error)
        assert read_execution(box["result"]) == "executed"

    def test_deadline_after_handoff_settles_may_have_run(self):
        from outcome_utils import MCP_MAY_HAVE_RUN_TEXT, read_execution

        wrapper, sdk = self._wrapper(timeout=0.3, shielded=True)

        result = wrapper.call_tool("t", {})

        assert MCP_MAY_HAVE_RUN_TEXT in result["error"]
        assert result["error_type"] == "mcp_may_have_run"
        assert read_execution(result) == "unknown"

    def test_sdk_failure_after_handoff_settles_may_have_run(self):
        from outcome_utils import MCP_MAY_HAVE_RUN_TEXT

        wrapper, sdk = self._wrapper(timeout=5)
        sdk.error = ConnectionResetError("pipe broke")
        box = self._call_in_thread(wrapper, "t")
        assert sdk.entered.wait(2)
        sdk.release()
        box["thread"].join(timeout=2)

        assert MCP_MAY_HAVE_RUN_TEXT in box["result"]["error"]
        assert sdk.calls == ["t"]

    def test_closure_after_handoff_settles_may_have_run(self):
        from outcome_utils import MCP_MAY_HAVE_RUN_TEXT

        wrapper, sdk = self._wrapper(timeout=5)
        box = self._call_in_thread(wrapper, "t")
        assert sdk.entered.wait(2)

        wrapper.close()
        box["thread"].join(timeout=2)

        assert MCP_MAY_HAVE_RUN_TEXT in box["result"]["error"]

    def test_late_reply_does_not_replace_settled_outcome(self):
        from outcome_utils import MCP_MAY_HAVE_RUN_TEXT, with_execution

        req = mcp_client._ToolRequest("t", {}, server="srv")
        assert req.try_commit_handoff(lambda: True) is True
        req.abandon("timeout")

        req.settle_reply(with_execution(_tool_outcome(output="late"), "executed"))

        assert MCP_MAY_HAVE_RUN_TEXT in req.future.result(timeout=1)["error"]

    def test_late_sdk_reply_after_caller_settlement_is_not_delivered(self):
        from outcome_utils import MCP_MAY_HAVE_RUN_TEXT

        wrapper, sdk = self._wrapper(timeout=0.3, shielded=True)
        settled = wrapper.call_tool("t", {})
        sdk.release()  # the SDK now completes with a reply after settlement
        assert _wait_until(lambda: wrapper.pending_requests == 0)

        assert MCP_MAY_HAVE_RUN_TEXT in settled["error"]
        assert "done" not in settled["error"]


class TestClosureRacesHandoff(TestWithdrawOrCommit):
    """Task 2.3: disable/replacement racing handoff is classified truthfully."""

    # Reuse the barrier helper only; do not re-run the parent's tests.
    test_withdrawal_before_commit_makes_no_sdk_call = None
    test_commit_before_withdrawal_makes_one_sdk_call = None
    test_commit_after_budget_expiry_withdraws = None
    test_commit_with_closed_admission_withdraws = None

    def _manager(self, wrapper):
        mgr = MCPManager([{"name": "srv", "transport": "stdio", "command": ["x"]}])
        mgr._wrappers["srv"] = wrapper
        return mgr

    @pytest.mark.parametrize("close", ["disable", "replace"])
    def test_closure_winning_before_handoff_is_not_dispatched(self, close):
        from outcome_utils import read_execution

        wrapper, sdk = self._wrapper(timeout=5)
        mgr = self._manager(wrapper)
        reached, proceed, gate = self._barrier_commit()
        with gate:
            box = self._call_in_thread(wrapper, "t")
            assert reached.wait(2)
            if close == "disable":
                mgr.set_enabled("srv", False)
            else:
                mgr._register_wrapper("srv", MagicMock(tools=[]))
            proceed.set()
            box["thread"].join(timeout=2)

        assert read_execution(box["result"]) == "refused"
        assert sdk.calls == []

    @pytest.mark.parametrize("close", ["disable", "replace"])
    def test_handoff_winning_before_closure_may_have_run(self, close):
        from outcome_utils import MCP_MAY_HAVE_RUN_TEXT, read_execution

        wrapper, sdk = self._wrapper(timeout=5)
        mgr = self._manager(wrapper)
        box = self._call_in_thread(wrapper, "t")
        assert sdk.entered.wait(2)

        if close == "disable":
            mgr.set_enabled("srv", False)
        else:
            mgr._register_wrapper("srv", MagicMock(tools=[]))
        box["thread"].join(timeout=2)

        assert read_execution(box["result"]) != "refused"
        assert MCP_MAY_HAVE_RUN_TEXT in box["result"]["error"]
        assert sdk.calls == ["t"]


class TestOwnerPlumbing(_BoundedFixture):
    """Task 3.2: owner handle + cancel signal flow from ReAct to the wrapper."""

    def test_react_dispatch_passes_owner_and_cancel_signal_to_manager(self):
        import react_loop
        from mcp_uncertainty import McpUncertainty
        from tests.execution_harness import RecordingExecutor, ScriptedLLM, build_context

        manager = MagicMock()
        manager.has_tool.return_value = True
        manager.server_name_for_tool.return_value = "srv"
        manager.server_has_oauth.return_value = False
        manager.call_tool.return_value = _tool_outcome(output="ok")
        handle = McpUncertainty()
        ctx = build_context(ScriptedLLM(["{}"]), RecordingExecutor(),
                            mcp_manager=manager, mcp_uncertainty=handle)
        ctx.builtin_executor = None

        react_loop._dispatch_tool(ctx, {"action": "tool", "tool": "remote", "args": {}},
                                  lambda _m: None)

        _args, kwargs = manager.call_tool.call_args
        assert kwargs == {"owner": handle, "cancel_event": ctx.cancel_event}

    def test_manager_forwards_owner_and_cancel_signal_to_wrapper(self):
        from mcp_uncertainty import McpUncertainty

        mgr = MCPManager([{"name": "srv", "transport": "stdio", "command": ["x"]}])
        mgr._loop = self.loop
        wrapper = MagicMock()
        wrapper.call_tool.return_value = _tool_outcome(output="ok")
        mgr._wrappers["srv"] = wrapper
        mgr._tool_to_server["t"] = "srv"
        handle, cancel = McpUncertainty(), threading.Event()

        mgr.call_tool("t", {"k": "v"}, owner=handle, cancel_event=cancel)

        wrapper.call_tool.assert_called_once_with(
            "t", {"k": "v"}, owner=handle, cancel_event=cancel,
        )

    def test_wrapper_accepts_owner_without_logging_arguments(self, caplog):
        from mcp_uncertainty import McpUncertainty

        wrapper, sdk = self._wrapper(timeout=5)
        sdk.release()
        with caplog.at_level(logging.DEBUG):
            result = wrapper.call_tool(
                "t", {"api_token": "s3cr3t-arg-value"}, owner=McpUncertainty(),
                cancel_event=threading.Event(),
            )

        assert result["success"] is True
        assert "s3cr3t-arg-value" not in caplog.text


class TestOwnerRegistrationAndStamping(_BoundedFixture):
    """Task 3.3: register before submission; stamp before the caller wakes."""

    def test_request_is_registered_with_owner_before_loop_submission(self):
        from mcp_uncertainty import McpUncertainty

        wrapper, sdk = self._wrapper(timeout=5)
        sdk.release()
        handle, order = McpUncertainty(), []
        real_register, real_post = handle.register, wrapper._loop.call_soon_threadsafe
        with patch.object(handle, "register",
                          side_effect=lambda r: (order.append("register"), real_register(r))), \
             patch.object(wrapper._loop, "call_soon_threadsafe",
                          side_effect=lambda *a: (order.append("post"), real_post(*a))):
            wrapper.call_tool("t", {}, owner=handle)

        assert order[:2] == ["register", "post"]

    @pytest.mark.parametrize("path", ["deadline", "sdk_failure", "owner_cancel"])
    def test_may_have_run_latches_owner_before_caller_wakes(self, path):
        from mcp_uncertainty import McpUncertainty

        wrapper, sdk = self._wrapper(timeout=0.3 if path == "deadline" else 5,
                                     shielded=path == "deadline")
        handle, seen_at_wake = McpUncertainty(), []
        real_register = handle.register

        def _spy(req):
            req.future.add_done_callback(lambda _f: seen_at_wake.append(handle.latched))
            real_register(req)

        cancel = threading.Event()
        with patch.object(handle, "register", side_effect=_spy):
            box = self._call_in_thread(wrapper, "t", owner=handle, cancel_event=cancel)
            assert sdk.entered.wait(2)
            if path == "sdk_failure":
                sdk.error = RuntimeError("transport dropped")
                sdk.release()
            elif path == "owner_cancel":
                cancel.set()
            box["thread"].join(timeout=3)

        assert seen_at_wake == [True]

    @pytest.mark.parametrize("path", ["capacity", "queued_cancel", "reply", "tool_error"])
    def test_not_dispatched_or_definitive_outcome_leaves_owner_unset(self, path):
        from mcp_uncertainty import McpUncertainty

        wrapper, sdk = self._wrapper(max_pending=1 if path == "capacity" else 2,
                                     timeout=5, shielded=True)
        handle = McpUncertainty()
        if path in ("capacity", "queued_cancel"):
            self._call_in_thread(wrapper, "busy")  # unowned call holds the SDK
            assert sdk.entered.wait(2)
            cancel = threading.Event()
            box = self._call_in_thread(wrapper, "t", owner=handle, cancel_event=cancel)
            if path == "queued_cancel":
                assert _wait_until(lambda: wrapper.queue.qsize() == 1)
                cancel.set()
            box["thread"].join(timeout=3)
        else:
            sdk.result = MagicMock(isError=path == "tool_error", content=[_text_item("r")])
            sdk.release()
            wrapper.call_tool("t", {}, owner=handle)

        assert handle.latched is False

    def test_retired_request_is_unregistered_from_owner(self):
        from mcp_uncertainty import McpUncertainty

        wrapper, sdk = self._wrapper(timeout=5)
        sdk.release()
        handle = McpUncertainty()

        wrapper.call_tool("t", {}, owner=handle)

        assert _wait_until(lambda: handle.live_requests == 0)


class TestOwnerScopedResolve(_BoundedFixture):
    """Task 3.4: cancel/abandon resolves only the owner's live requests."""

    def _two_owners(self):
        from mcp_uncertainty import McpUncertainty

        wrapper, sdk = self._wrapper(max_pending=4, timeout=5)
        a, b = McpUncertainty(), McpUncertainty()
        a_sent = self._call_in_thread(wrapper, "a_sent", owner=a)
        assert sdk.entered.wait(2)
        a_unsent = self._call_in_thread(wrapper, "a_unsent", owner=a)
        b_req = self._call_in_thread(wrapper, "b_req", owner=b)
        assert _wait_until(lambda: wrapper.queue.qsize() == 2)
        return wrapper, sdk, a, b, a_sent, a_unsent, b_req

    def test_resolve_withdraws_owner_unsent_request(self):
        from outcome_utils import read_execution

        wrapper, sdk, a, _b, _sent, a_unsent, _b_req = self._two_owners()

        a.resolve("owner cancelled")
        a_unsent["thread"].join(timeout=2)

        assert read_execution(a_unsent["result"]) == "refused"
        sdk.release()
        assert _wait_until(lambda: wrapper.pending_requests == 0)
        assert "a_unsent" not in sdk.calls

    def test_resolve_latches_owner_dispatched_request(self):
        from outcome_utils import MCP_MAY_HAVE_RUN_TEXT

        _w, _sdk, a, _b, a_sent, _unsent, _b_req = self._two_owners()

        a.resolve("owner abandoned")
        a_sent["thread"].join(timeout=2)

        assert a.latched is True
        assert MCP_MAY_HAVE_RUN_TEXT in a_sent["result"]["error"]

    def test_resolve_leaves_other_owner_untouched(self):
        from outcome_utils import read_execution

        _w, sdk, a, b, _sent, _unsent, b_req = self._two_owners()

        a.resolve("owner cancelled")
        assert b_req["thread"].is_alive()
        sdk.release()
        b_req["thread"].join(timeout=3)

        assert b.latched is False
        assert read_execution(b_req["result"]) == "executed"

    def test_poll_only_wait_changes_nothing(self):
        from outcome_utils import read_execution

        _w, sdk, a, _b, a_sent, a_unsent, _b_req = self._two_owners()

        for _ in range(5):  # a waiter that only polls owner state
            assert a.latched is False and a.live_requests == 2
        sdk.release()
        a_sent["thread"].join(timeout=3)
        a_unsent["thread"].join(timeout=3)

        assert a.latched is False
        assert read_execution(a_sent["result"]) == "executed"
        assert read_execution(a_unsent["result"]) == "executed"


class TestOAuthSecretRegistryWiring:
    """Task 3.7: the manager's shared registry reaches every OAuth provider it builds."""

    def test_non_interactive_provider_receives_the_manager_registry(self, tmp_path, monkeypatch):
        from secret_masking import SecretRegistry

        registry = SecretRegistry()
        built: list[dict] = []
        monkeypatch.setattr(mcp_client.mcp_oauth, "CallbackServer", lambda **_kw: object())
        monkeypatch.setattr(
            mcp_client.mcp_oauth.OAuthProviderFactory, "build",
            staticmethod(lambda *a, **kw: built.append(kw) or object()),
        )
        cfg = {"name": "srv", "transport": "http", "url": "https://mcp.example.invalid",
               "oauth": {"client_id": "cid", "client_secret": "csec", "cert_path": "c", "key_path": "k"}}
        manager = MCPManager([cfg], mcp_tokens_dir=tmp_path, secret_registry=registry)
        loop = asyncio.new_event_loop()
        try:
            wrapper = _SdkClientWrapper(cfg, loop)
            manager._configure_wrapper(wrapper)
            loop.run_until_complete(wrapper._prepare_oauth_provider(cfg["oauth"]))
        finally:
            loop.close()
        assert built[0]["secret_registry"] is registry


# --- Task 9.3: D8 sweep — handled MCP failures carry error_type/err as fields --

from structlog.testing import capture_logs  # noqa: E402


def _mcp_failure(logs: list[dict], event: str) -> dict:
    matches = [r for r in logs if r.get("event") == event]
    assert len(matches) == 1, [r.get("event") for r in logs]
    return matches[0]


def _boom(message: str = "synthetic boom") -> MagicMock:
    return MagicMock(side_effect=RuntimeError(message))


class TestD8McpFailureFields:
    def test_connect_failure_records_error_type_and_err(self) -> None:
        cfg = {"name": "srv", "transport": "stdio", "command": ["x"]}
        wrapper = _SdkClientWrapper(cfg, MagicMock())
        wrapper._ready_future.set_exception(RuntimeError("synthetic connect"))
        with capture_logs() as logs:
            assert wrapper.connect() == []
        record = _mcp_failure(logs, "MCP connect failed")
        assert record["log_level"] == "error"
        assert record["server"] == "srv"
        assert record["error_type"] == "RuntimeError"
        assert record["err"] == "synthetic connect"

    def test_session_error_after_ready_records_error_type(self) -> None:
        cfg = {"name": "srv", "transport": "bogus"}
        loop = asyncio.new_event_loop()
        try:
            wrapper = _SdkClientWrapper(cfg, loop)
            wrapper._ready_future.set_result([])
            with capture_logs() as logs:
                loop.run_until_complete(wrapper._session_runner())
        finally:
            loop.close()
        record = _mcp_failure(logs, "MCP session error")
        assert record["log_level"] == "error"
        assert record["server"] == "srv"
        assert record["error_type"] == "ValueError"
        assert "Unknown transport" in record["err"]

    def test_close_all_close_error_records_error_type(self) -> None:
        mgr = MCPManager([{"name": "srv", "transport": "stdio", "command": ["x"]}])
        wrapper = MagicMock()
        wrapper.close = _boom()
        mgr._wrappers["srv"] = wrapper
        with capture_logs() as logs:
            mgr.close_all()
        record = _mcp_failure(logs, "MCP close error")
        assert (record["server"], record["error_type"], record["err"]) == (
            "srv", "RuntimeError", "synthetic boom"
        )

    def test_close_all_cancel_wait_failure_is_recorded(self) -> None:
        mgr = MCPManager([])
        wrapper = MagicMock()
        wrapper.drain_task.return_value = object()
        mgr._wrappers["srv"] = wrapper
        mgr._loop = MagicMock()
        mgr._loop.is_running.return_value = True
        future = MagicMock()
        future.result.side_effect = RuntimeError("synthetic wait")
        with patch.object(mcp_client.asyncio, "run_coroutine_threadsafe", return_value=future) as rct:
            with capture_logs() as logs:
                mgr.close_all()
        rct.call_args.args[0].close()
        record = _mcp_failure(logs, "MCP close: waiting for session shutdown failed")
        assert record["error_type"] == "RuntimeError"

    def test_stop_loop_close_failure_is_recorded(self) -> None:
        mgr = MCPManager([])
        mgr._loop = MagicMock()
        mgr._loop.close = _boom()
        with capture_logs() as logs:
            mgr._stop_loop()
        record = _mcp_failure(logs, "MCP event loop close failed")
        assert record["error_type"] == "RuntimeError"

    def test_revoke_failures_record_error_type(self, tmp_path: Path) -> None:
        cfg = {"name": "srv", "transport": "http", "url": "https://x", "oauth": {"callback_port": 8000}}
        mgr = MCPManager([cfg], mcp_tokens_dir=tmp_path)
        wrapper = MagicMock()
        wrapper.close = _boom()
        mgr._wrappers["srv"] = wrapper
        with patch.object(Path, "unlink", side_effect=OSError("synthetic unlink")):
            with capture_logs() as logs:
                assert mgr.revoke_server("srv") is True
        unlink = _mcp_failure(logs, "MCP revoke: could not delete token file")
        assert (unlink["server"], unlink["error_type"]) == ("srv", "OSError")
        close = _mcp_failure(logs, "MCP revoke close error")
        assert (close["server"], close["error_type"]) == ("srv", "RuntimeError")

    def test_disable_close_error_records_error_type(self) -> None:
        mgr = MCPManager([{"name": "srv", "transport": "stdio", "command": ["x"]}])
        wrapper = MagicMock()
        wrapper.close = _boom()
        mgr._wrappers["srv"] = wrapper
        with capture_logs() as logs:
            mgr.set_enabled("srv", False)
        record = _mcp_failure(logs, "MCP close error")
        assert (record["server"], record["error_type"]) == ("srv", "RuntimeError")

    @pytest.mark.parametrize(
        ("method", "args", "event"),
        [
            ("list_resources", (), "MCP list_resources failed"),
            ("read_resource", ("res://x",), "MCP read_resource failed"),
            ("list_prompts", (), "MCP list_prompts failed"),
            ("get_prompt", ("p",), "MCP get_prompt failed"),
        ],
    )
    def test_resource_and_prompt_failures_record_error_type(
        self, method: str, args: tuple, event: str
    ) -> None:
        mgr = MCPManager([])
        wrapper = MagicMock(connected=True, timeout=1)
        mgr._wrappers["srv"] = wrapper
        mgr._loop = MagicMock()
        future = MagicMock()
        future.result.side_effect = RuntimeError("synthetic op")
        with patch.object(mcp_client.asyncio, "run_coroutine_threadsafe", return_value=future) as rct:
            with capture_logs() as logs:
                getattr(mgr, method)("srv", *args)
        rct.call_args.args[0].close()
        record = _mcp_failure(logs, event)
        assert (record["server"], record["error_type"], record["err"]) == (
            "srv", "RuntimeError", "synthetic op"
        )

    def test_oauth_flow_error_records_error_type(self, tmp_path: Path) -> None:
        cfg = {"name": "srv", "transport": "http", "url": "https://x", "oauth": {}}
        mgr = MCPManager([cfg], mcp_tokens_dir=tmp_path)
        mgr._loop = MagicMock()
        future = MagicMock()
        future.result.side_effect = RuntimeError("synthetic flow")
        with patch.object(mcp_client.asyncio, "run_coroutine_threadsafe", return_value=future) as rct:
            with capture_logs() as logs:
                result = mgr.start_oauth_flow("srv")
        rct.call_args.args[0].close()
        assert result == {"success": False, "error": "synthetic flow"}
        record = _mcp_failure(logs, "MCP OAuth flow error")
        assert (record["server"], record["error_type"]) == ("srv", "RuntimeError")


def test_probe_tools_list_parse_error_records_error_type() -> None:
    """D8 (9.3): the probe parse failure keeps its cause class as a field."""
    response = httpx.Response(
        200, headers={"content-type": "application/json"}, content=b"{not json"
    )
    with capture_logs() as logs:
        assert MCPManager._extract_first_tool_name(response) is None
    record = _mcp_failure(logs, "MCP probe tools/list parse error")
    assert record["log_level"] == "debug"
    assert record["error_type"] == "JSONDecodeError"
