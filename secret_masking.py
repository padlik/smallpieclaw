"""
secret_masking.py
-----------------
The single masking set shared by every masking consumer (design D2, ADR-0056).

:class:`SecretRegistry` holds the boot sources — ``[secrets]`` vault values,
resolved config credentials, MCP ``env``/``headers`` values — plus secrets
registered at run time (OAuth tokens). It hands out raw secret values; the
consumers keep their own matching and decoding (``build_redaction_needles``,
``redact_vault_secrets``).
"""

from __future__ import annotations

import threading
from collections.abc import Iterable
from typing import Any

from vault import VaultSnapshot

# Minimum length of a value masked in log records; shorter values would erase
# ordinary text through substring matches (shell and read-time masking keep
# every non-empty value).
MIN_LOG_NEEDLE_LEN = 6


class SecretRegistry:
    """Lock-protected set of secret values with reference-swapped needle views."""

    def __init__(self, values: Iterable[str] = ()) -> None:
        """Start with *values* (non-string and empty values are ignored)."""
        self._lock = threading.Lock()
        self._values = {v for v in values if isinstance(v, str) and v}
        self._publish()

    def _publish(self) -> None:
        """Rebuild both views and publish them by reference swap (caller holds the lock)."""
        all_values = tuple(sorted(self._values))
        self._log = tuple(v for v in all_values if len(v) >= MIN_LOG_NEEDLE_LEN)
        self._all = all_values

    @classmethod
    def from_boot(
        cls,
        vault: VaultSnapshot,
        *,
        mcp_servers: Iterable[Any] = (),
        config_values: Iterable[str] = (),
    ) -> SecretRegistry:
        """Build the registry from the boot sources.

        *mcp_servers* are parsed MCP server configs; every value of their
        free-form ``env`` and ``headers`` maps is treated as a secret.
        *config_values* are the resolved declared config credentials
        (``config_schema.iter_secret_values``).
        """
        values = list(vault.secret_values())
        values.extend(config_values)
        for server in mcp_servers:
            for mapping in (getattr(server, "env", None), getattr(server, "headers", None)):
                values.extend((mapping or {}).values())
        return cls(values)

    def register_secret(self, value: str) -> None:
        """Add a secret obtained at run time (e.g. an OAuth token)."""
        if not isinstance(value, str) or not value:
            return
        with self._lock:
            if value in self._values:
                return
            self._values.add(value)
            self._publish()

    def log_needles(self) -> tuple[str, ...]:
        """Values of at least six characters (write-time log redaction)."""
        return self._log

    def all_needles(self) -> tuple[str, ...]:
        """Every non-empty value (shell output and read-time log masking)."""
        return self._all


def masking_needles(owner: Any) -> tuple[str, ...]:
    """Return the shell/read-time masking values for a built-in tool owner.

    Uses the owner's shared ``_secret_registry`` (``all_needles``, no minimum
    length). Owners built without a registry (tests, ad-hoc callers) fall
    back to their startup ``_vault_secrets`` list. Never reads the vault file.
    """
    registry = getattr(owner, "_secret_registry", None)
    if isinstance(registry, SecretRegistry):
        return registry.all_needles()
    return tuple(v for v in (getattr(owner, "_vault_secrets", None) or []) if isinstance(v, str) and v)
