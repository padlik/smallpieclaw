"""
vault.py
--------
Boot-time vault snapshot (design D1, ADR-0055).

The vault file is read, parsed and validated exactly once per process into an
immutable :class:`VaultSnapshot`. Every consumer (``sec:`` config resolution,
provider credentials, embedding and graph-memory credentials, ``secret_get``,
masking) reads from the snapshot and never opens the file again.

Layout: at most two tables, ``[secrets]`` (credentials) and ``[values]``
(plain settings), each holding only string values, with key names unique
across both. A vault made only of top-level string keys is the legacy flat
format and is treated as ``[secrets]``.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Literal

from config_schema import parse_vault_content
from exceptions import ConfigError

Section = Literal["secrets", "values"]
_SECTIONS: tuple[Section, ...] = ("secrets", "values")


@dataclass(frozen=True)
class VaultEntry:
    """One vault value and the section that holds it."""

    value: str = field(repr=False)
    section: Section


@dataclass(frozen=True)
class VaultSnapshot:
    """Immutable, validated in-memory copy of the vault file."""

    _entries: Mapping[str, VaultEntry] = field(default_factory=lambda: MappingProxyType({}), repr=False)
    legacy_flat: bool = False

    @classmethod
    def empty(cls) -> VaultSnapshot:
        """Return a snapshot with no keys (no vault configured or file absent)."""
        return cls()

    @classmethod
    def load(cls, path: str) -> VaultSnapshot:
        """Read, parse and validate the vault file at *path*.

        Raises:
            ConfigError: When the file is unreadable, is not valid TOML, or
                violates the sectioned layout; the message names the
                offending key or table and how to fix it.
        """
        try:
            with open(path, encoding="utf-8") as fh:
                content = fh.read()
        except OSError as exc:
            raise ConfigError(f"Cannot read vault file at {path!r}: {exc}") from None
        data = parse_vault_content(content, path, require_all_strings=False)
        return cls.from_mapping(data)

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any]) -> VaultSnapshot:
        """Validate a parsed TOML table and build a snapshot from it."""
        tables = [k for k, v in data.items() if isinstance(v, dict)]
        for name in tables:
            if name not in _SECTIONS:
                raise ConfigError(
                    f"Vault table [{name}] is not supported: "
                    "move its keys under [secrets] or [values]."
                )
        top_level = [k for k, v in data.items() if not isinstance(v, dict)]
        if tables and top_level:
            raise ConfigError(
                "Vault mixes top-level keys with [secrets]/[values] sections: "
                f"move key '{top_level[0]}' into a section."
            )
        entries: dict[str, VaultEntry] = {}
        if not tables:
            for key, value in data.items():
                entries[key] = VaultEntry(_require_string(key, value), "secrets")
            return cls(MappingProxyType(entries), legacy_flat=bool(entries))
        for section in _SECTIONS:
            for key, value in data.get(section, {}).items():
                if key in entries:
                    raise ConfigError(
                        f"Vault key '{key}' appears in both [secrets] and [values]; "
                        "key names must be unique."
                    )
                entries[key] = VaultEntry(_require_string(key, value), section)
        return cls(MappingProxyType(entries))

    def get(self, key: str) -> VaultEntry | None:
        """Return the entry for *key*, or ``None`` when the vault lacks it."""
        return self._entries.get(key)

    def as_mapping(self) -> Mapping[str, str]:
        """Return a read-only ``{key: value}`` view across both sections."""
        return MappingProxyType({k: e.value for k, e in self._entries.items()})

    def secret_values(self) -> tuple[str, ...]:
        """Return every ``[secrets]`` value (legacy flat keys included)."""
        return tuple(e.value for e in self._entries.values() if e.section == "secrets")

    def short_secret_keys(self, min_len: int = 6) -> tuple[str, ...]:
        """Return ``[secrets]`` keys whose value is shorter than *min_len*."""
        return tuple(
            k for k, e in self._entries.items()
            if e.section == "secrets" and len(e.value) < min_len
        )


def _require_string(key: str, value: Any) -> str:
    """Return *value* when it is a string, else raise the D1 type error."""
    if not isinstance(value, str):
        raise ConfigError(f"Vault key '{key}' must be a string (got {type(value).__name__}).")
    return value
