"""Tests for vault.py — the boot-time vault snapshot (design D1)."""

from __future__ import annotations

from pathlib import Path

import pytest

from exceptions import ConfigError
from vault import VaultEntry, VaultSnapshot


def _write(tmp_path: Path, text: str) -> str:
    path = tmp_path / "secrets.toml"
    path.write_text(text, encoding="utf-8")
    return str(path)


class TestVaultSnapshotLoad:
    def test_sectioned_vault_classifies_each_key(self, tmp_path: Path) -> None:
        path = _write(
            tmp_path,
            '[secrets]\nOPENAI_API_KEY = "sk-abc123"\n'
            '[values]\nOLLAMA_HOST = "http://localhost:11434"\n',
        )
        snap = VaultSnapshot.load(path)
        assert snap.get("OPENAI_API_KEY") == VaultEntry("sk-abc123", "secrets")
        assert snap.get("OLLAMA_HOST") == VaultEntry("http://localhost:11434", "values")

    def test_legacy_flat_vault_loads_as_secrets(self, tmp_path: Path) -> None:
        path = _write(tmp_path, 'A = "value-one"\nB = "value-two"\n')
        snap = VaultSnapshot.load(path)
        assert snap.legacy_flat is True
        assert snap.get("A") == VaultEntry("value-one", "secrets")
        assert snap.get("B") == VaultEntry("value-two", "secrets")

    def test_empty_file_gives_empty_snapshot(self, tmp_path: Path) -> None:
        snap = VaultSnapshot.load(_write(tmp_path, ""))
        assert (snap.legacy_flat, snap.get("ANY")) == (False, None)


class TestVaultSnapshotValidation:
    def test_unsupported_table_is_rejected(self, tmp_path: Path) -> None:
        path = _write(tmp_path, '[jira]\nuser = "x"\n')
        with pytest.raises(ConfigError) as exc:
            VaultSnapshot.load(path)
        assert str(exc.value) == (
            "Vault table [jira] is not supported: move its keys under [secrets] or [values]."
        )

    def test_top_level_key_mixed_with_section_is_rejected(self, tmp_path: Path) -> None:
        path = _write(tmp_path, 'X = "v"\n[secrets]\nK = "secret-1"\n')
        with pytest.raises(ConfigError) as exc:
            VaultSnapshot.load(path)
        assert str(exc.value) == (
            "Vault mixes top-level keys with [secrets]/[values] sections: "
            "move key 'X' into a section."
        )

    def test_key_in_both_sections_is_rejected(self, tmp_path: Path) -> None:
        path = _write(tmp_path, '[secrets]\nTOKEN = "a-secret"\n[values]\nTOKEN = "plain"\n')
        with pytest.raises(ConfigError) as exc:
            VaultSnapshot.load(path)
        assert str(exc.value) == (
            "Vault key 'TOKEN' appears in both [secrets] and [values]; key names must be unique."
        )

    @pytest.mark.parametrize(
        ("text", "message"),
        [
            ("[values]\nPORT = 443\n", "Vault key 'PORT' must be a string (got int)."),
            ("PORT = 443\n", "Vault key 'PORT' must be a string (got int)."),
            ("[secrets]\n[secrets.inner]\nk = \"v\"\n", "Vault key 'inner' must be a string (got dict)."),
        ],
        ids=["in-section", "top-level", "nested-table-in-section"],
    )
    def test_non_string_value_is_rejected(self, tmp_path: Path, text: str, message: str) -> None:
        with pytest.raises(ConfigError) as exc:
            VaultSnapshot.load(_write(tmp_path, text))
        assert str(exc.value) == message


class TestVaultSnapshotViews:
    def test_short_secret_keys_lists_only_short_secrets(self, tmp_path: Path) -> None:
        path = _write(
            tmp_path,
            '[secrets]\nPIN = "1234"\nLONG = "abcdef"\n[values]\nPORT = "443"\n',
        )
        assert VaultSnapshot.load(path).short_secret_keys() == ("PIN",)

    def test_repr_never_shows_values(self) -> None:
        snap = VaultSnapshot.from_mapping({"secrets": {"API": "synthetic-secret-value"}})
        assert "synthetic-secret-value" not in repr(snap)

    def test_entry_repr_never_shows_value(self) -> None:
        assert "synthetic-secret-value" not in repr(VaultEntry("synthetic-secret-value", "secrets"))
