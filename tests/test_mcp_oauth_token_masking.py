"""OAuth tokens enter the shared masking registry on load and independently of persistence."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import patch

import pytest
from mcp.shared.auth import OAuthToken

from mcp_oauth import FileTokenStorage
from secret_masking import SecretRegistry

ACCESS = "persisted-access-tok-123"
REFRESH = "persisted-refresh-tok-456"


def _write(tmp_path: Path) -> None:
    (tmp_path / "srv.json").write_text(json.dumps(
        {"token": {"access_token": ACCESS, "refresh_token": REFRESH, "token_type": "Bearer"}}
    ))


def _storage(tmp_path: Path, reg: SecretRegistry) -> FileTokenStorage:
    return FileTokenStorage("srv", tmp_path, "cid", "csecret", secret_registry=reg)


def test_get_tokens_registers_persisted_tokens(tmp_path: Path) -> None:
    _write(tmp_path)
    reg = SecretRegistry()
    asyncio.run(_storage(tmp_path, reg).get_tokens())
    assert {ACCESS, REFRESH} <= set(reg.all_needles())


def test_read_status_registers_persisted_tokens(tmp_path: Path) -> None:
    _write(tmp_path)
    reg = SecretRegistry()
    _storage(tmp_path, reg).read_status()
    assert {ACCESS, REFRESH} <= set(reg.all_needles())


def test_set_tokens_registers_even_when_persistence_fails(tmp_path: Path) -> None:
    reg = SecretRegistry()
    st = _storage(tmp_path, reg)
    tok = OAuthToken(access_token="fresh-access-789", refresh_token="fresh-refresh-012")
    with patch.object(FileTokenStorage, "_atomic_write", side_effect=OSError("disk full")):
        with pytest.raises(OSError):
            asyncio.run(st.set_tokens(tok))
    assert {"fresh-access-789", "fresh-refresh-012"} <= set(reg.all_needles())


def test_manager_token_info_registers_persisted_tokens(tmp_path: Path) -> None:
    from mcp_client import MCPManager

    _write(tmp_path)
    reg = SecretRegistry()
    cfg = {"name": "srv", "transport": "http", "url": "https://example.invalid/mcp",
           "oauth": {"client_id": "cid", "client_secret": "csecret"}}
    manager = MCPManager([cfg], mcp_tokens_dir=tmp_path, secret_registry=reg)
    assert manager.get_token_info("srv")["has_token"] is True
    assert {ACCESS, REFRESH} <= set(reg.all_needles())
