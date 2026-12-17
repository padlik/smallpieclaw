"""Task 9.4: D8 sweep of ``mcp_oauth`` handled failures (synthetic data only)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import MagicMock, patch

from structlog.testing import capture_logs

import mcp_oauth
from mcp_oauth import FileTokenStorage

_SECRET = "synthetic-token-value-xyz"


def _storage(tmp_path: Path) -> FileTokenStorage:
    return FileTokenStorage("srv", tmp_path, "cid", "csecret")


def _one(logs: list[dict], event: str) -> dict:
    matches = [r for r in logs if r.get("event") == event]
    assert len(matches) == 1, [r.get("event") for r in logs]
    return matches[0]


def test_corrupt_token_file_records_error_type_only(tmp_path: Path) -> None:
    (tmp_path / "srv.json").write_text("{" + _SECRET, encoding="utf-8")
    with capture_logs() as logs:
        assert asyncio.run(_storage(tmp_path).get_tokens()) is None
    record = _one(logs, "MCP token file is unreadable or corrupt")
    assert (record["server"], record["error_type"]) == ("srv", "JSONDecodeError")
    assert "err" not in record and _SECRET not in repr(record)


def test_malformed_token_data_records_error_type_only(tmp_path: Path) -> None:
    (tmp_path / "srv.json").write_text(json.dumps({"token": {"refresh_token": _SECRET}}))
    with capture_logs() as logs:
        assert asyncio.run(_storage(tmp_path).get_tokens()) is None
    record = _one(logs, "MCP token data is malformed")
    assert (record["server"], record["error_type"]) == ("srv", "KeyError")
    assert "err" not in record and _SECRET not in repr(record)


def test_malformed_client_info_records_error_type_only(tmp_path: Path) -> None:
    (tmp_path / "srv.json").write_text(json.dumps({"client_info": {"client_secret": _SECRET}}))
    with capture_logs() as logs:
        asyncio.run(_storage(tmp_path).get_client_info())
    record = _one(logs, "MCP client_info is malformed; using pre-seeded credentials")
    assert (record["server"], record["error_type"]) == ("srv", "ValidationError")
    assert "err" not in record and _SECRET not in repr(record)


def test_malformed_oauth_metadata_records_error_type_only(tmp_path: Path) -> None:
    (tmp_path / "srv.json").write_text(json.dumps({"oauth_metadata": {"issuer": _SECRET}}))
    with capture_logs() as logs:
        assert asyncio.run(_storage(tmp_path).get_oauth_metadata()) is None
    record = _one(logs, "MCP oauth_metadata is malformed; ignoring")
    assert (record["server"], record["error_type"]) == ("srv", "ValidationError")
    assert "err" not in record and _SECRET not in repr(record)


def test_token_write_failure_records_error_type_before_reraise(tmp_path: Path) -> None:
    storage = _storage(tmp_path)
    with patch.object(mcp_oauth.os, "replace", side_effect=OSError("synthetic replace")):
        with capture_logs() as logs:
            try:
                storage._atomic_write({"token": {"access_token": _SECRET}})
            except OSError:
                pass
            else:  # pragma: no cover - the write must fail
                raise AssertionError("expected OSError")
    record = _one(logs, "MCP failed to write token file")
    assert (record["server"], record["error_type"]) == ("srv", "OSError")
    assert record["err"] == "synthetic replace"
    assert _SECRET not in repr(record)


def test_callback_handler_error_records_error_type() -> None:
    server = mcp_oauth.CallbackServer.__new__(mcp_oauth.CallbackServer)
    reader = MagicMock()

    async def _boom(*_a: object, **_k: object) -> bytes:
        raise RuntimeError("synthetic callback")

    reader.readuntil = _boom
    reader.readline = _boom
    reader.read = _boom
    writer = MagicMock()

    async def _closed() -> None:
        return None

    writer.wait_closed = _closed
    with capture_logs() as logs:
        asyncio.run(server._handle(reader, writer))
    record = _one(logs, "OAuth callback handler error")
    assert record["error_type"] == "RuntimeError"


def test_cb_server_stop_failure_after_non_interactive_redirect_records_error_type() -> None:
    from unittest.mock import AsyncMock

    cb_server = MagicMock()
    cb_server.start = AsyncMock()
    cb_server.stop = AsyncMock(side_effect=RuntimeError("synthetic stop"))
    handler = mcp_oauth.make_redirect_handler(
        None, "srv", cb_server, chat_id=None, on_non_interactive=lambda: None
    )
    with capture_logs() as logs:
        try:
            asyncio.run(handler("https://auth.invalid/authorize?state=abc"))
        except RuntimeError as exc:
            assert "non-interactive OAuth redirect" in str(exc)
        else:  # pragma: no cover
            raise AssertionError("expected RuntimeError")
    record = _one(logs, "MCP cb_server stop after non-interactive redirect failed")
    assert (record["log_level"], record["server"], record["error_type"]) == (
        "debug", "srv", "RuntimeError"
    )


def test_telegram_auth_url_delivery_failure_records_error_type() -> None:
    import concurrent.futures

    future: concurrent.futures.Future = concurrent.futures.Future()
    future.set_exception(RuntimeError("synthetic delivery"))
    tg = MagicMock()
    tg.send_oauth_prompt = MagicMock(return_value=future)
    from unittest.mock import AsyncMock

    cb_server = MagicMock()
    cb_server.start = AsyncMock()
    handler = mcp_oauth.make_redirect_handler(tg, "srv", cb_server, chat_id=1)
    with capture_logs() as logs:
        try:
            asyncio.run(handler("https://auth.invalid/authorize?state=abc"))
        except RuntimeError:
            pass
        else:  # pragma: no cover
            raise AssertionError("expected RuntimeError")
    record = _one(logs, "MCP failed to deliver auth URL via Telegram")
    assert (record["server"], record["error_type"]) == ("srv", "RuntimeError")


# --- 9.3 gaps: OAuth-flow and connect-window sites in mcp_client -------------

from unittest.mock import AsyncMock  # noqa: E402

from mcp_client import MCPManager  # noqa: E402
from tests.test_mcp_oauth_probe import (  # noqa: E402
    _base_cfg,
    _patch_callback_server,
    _patch_provider_factory,
    _patch_session_runner,
    _run_flow,
)


def test_oauth_flow_failure_and_callback_stop_failure_record_error_type(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(
        mcp_oauth.CallbackServer, "start", AsyncMock(side_effect=RuntimeError("synthetic start"))
    )
    monkeypatch.setattr(
        mcp_oauth.CallbackServer, "stop", AsyncMock(side_effect=RuntimeError("synthetic stop"))
    )
    cfg, oauth_cfg = _base_cfg(tmp_path)
    manager = MCPManager([cfg], mcp_tokens_dir=tmp_path)
    with capture_logs() as logs:
        result = _run_flow(manager, cfg, oauth_cfg)
    assert result["success"] is False
    failed = _one(logs, "MCP OAuth flow failed")
    assert (failed["server"], failed["error_type"], failed["err"]) == (
        "srv", "RuntimeError", "synthetic start"
    )
    stop = _one(logs, "MCP callback server stop error")
    assert (stop["server"], stop["error_type"]) == ("srv", "RuntimeError")


def test_oauth_probe_task_error_records_error_type(tmp_path: Path, monkeypatch) -> None:
    _patch_callback_server(monkeypatch)
    _patch_provider_factory(monkeypatch)
    _patch_session_runner(monkeypatch, tmp_path, needs_auth=False, write_token=False)

    async def failing_probe(self, *_a: object) -> None:
        raise RuntimeError("synthetic probe")

    monkeypatch.setattr(MCPManager, "_probe_oauth_challenge", failing_probe)
    cfg, oauth_cfg = _base_cfg(tmp_path)
    manager = MCPManager([cfg], mcp_tokens_dir=tmp_path)
    with capture_logs() as logs:
        _run_flow(manager, cfg, oauth_cfg)
    record = _one(
        logs, "MCP OAuth probe task error; proceeding to session connection as fallback"
    )
    assert (record["server"], record["error_type"]) == ("srv", "RuntimeError")


def test_connect_window_close_failure_records_error_type() -> None:
    manager = MCPManager([{"name": "srv", "transport": "stdio", "command": ["x"]}])
    wrapper = MagicMock()
    wrapper.close = MagicMock(side_effect=RuntimeError("synthetic close"))

    def connect(name: str, _cfg: dict) -> None:
        manager._wrappers[name] = wrapper
        manager._enabled[name] = False  # disabled while the connect was in flight

    manager._connect_server = connect
    with capture_logs() as logs:
        manager.set_enabled("srv", True)
    record = _one(logs, "MCP close error")
    assert (record["server"], record["error_type"]) == ("srv", "RuntimeError")
