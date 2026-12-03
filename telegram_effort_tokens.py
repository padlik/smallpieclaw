"""telegram_effort_tokens.py
---------------------------
Opaque, bounded, in-memory callback tokens for the `/effort` keyboard
(task 5.2).

Scope boundary: like `telegram_model_selection`, this module only issues
tokens and resolves them back to what they were minted for, enforcing TTL
and user/chat binding. It never touches the registry or disk; redemption
validates through `ModelRegistry.set_effort` only.
"""

from __future__ import annotations

import secrets
import string
import threading
import time
from dataclasses import dataclass
from typing import Callable

#: Callback-data prefix; with a 22-character token it stays far under 64 bytes.
CALLBACK_PREFIX = "effortsel:"

#: Default time-to-live for an issued token, in seconds (age ``>= ttl`` expires).
DEFAULT_TTL_SECONDS = 300.0

#: Default bound on outstanding issuances kept in memory.
DEFAULT_MAX_ENTRIES = 128

#: Telegram's hard limit on callback_data length, in bytes.
_MAX_CALLBACK_BYTES = 64

#: The alphabet `secrets.token_urlsafe` draws from.
_TOKEN_CHARS = frozenset(string.ascii_letters + string.digits + "-_")


@dataclass(frozen=True)
class EffortIssuance:
    """What one opaque effort token stands for, recorded at mint time."""

    selector: str
    selection_revision: int
    choice: str
    user_id: int
    chat_id: int
    issued_at: float


class EffortTokenCache:
    """Bounded, lock-protected, non-durable store of `/effort` callback tokens."""

    def __init__(
        self,
        *,
        ttl_seconds: float = DEFAULT_TTL_SECONDS,
        max_entries: int = DEFAULT_MAX_ENTRIES,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Create an empty cache with the given TTL, size bound and clock."""
        self._ttl_seconds = ttl_seconds
        self._max_entries = max_entries
        self._clock = clock
        self._lock = threading.Lock()
        self._issuances: dict[str, EffortIssuance] = {}
        self._order: list[str] = []

    @property
    def capacity(self) -> int:
        """Maximum outstanding issuances retained; a keyboard must not mint more."""
        return self._max_entries

    def issue(self, selector: str, selection_revision: int, choice: str, *, user_id: int, chat_id: int) -> str:
        """Mint one opaque ``effortsel:<token>`` string for an exact choice.

        Evicts the oldest outstanding issuance once ``max_entries`` is exceeded.
        """
        token = secrets.token_urlsafe(16)
        issuance = EffortIssuance(selector, selection_revision, choice, user_id, chat_id, self._clock())
        with self._lock:
            self._issuances[token] = issuance
            self._order.append(token)
            while len(self._order) > self._max_entries:
                self._issuances.pop(self._order.pop(0), None)
        return f"{CALLBACK_PREFIX}{token}"

    def resolve(self, callback_data: object, *, user_id: int, chat_id: int) -> EffortIssuance | None:
        """Return the issuance behind ``callback_data`` for this owner, else ``None``.

        Every rejection (malformed, unknown, evicted, expired, foreign owner)
        is the same ``None``; a valid token is never consumed or invalidated.
        """
        # ASCII-only check first: one char is one byte, and nothing is ever encoded.
        if not isinstance(callback_data, str) or not callback_data.isascii():
            return None
        if len(callback_data) > _MAX_CALLBACK_BYTES:
            return None
        if not callback_data.startswith(CALLBACK_PREFIX):
            return None
        token = callback_data[len(CALLBACK_PREFIX):]
        if not token or not _TOKEN_CHARS.issuperset(token):
            return None
        with self._lock:
            issuance = self._issuances.get(token)
            if issuance is None or self._clock() - issuance.issued_at >= self._ttl_seconds:
                return None
        if issuance.user_id != user_id or issuance.chat_id != chat_id:
            return None
        return issuance
