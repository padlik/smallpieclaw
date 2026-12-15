"""Telegram `/models` browsing helpers (paginate-telegram-models).

Scope boundary: Telegram-layer presentation state only. Decides when a plain
`/models` open should refresh the advisory cache automatically, throttles those
automatic attempts, and keeps bounded, expiring per-message browse state over a
captured catalog snapshot. Never touches the selection preference, the
registry's persistence, or provider discovery.
"""

from __future__ import annotations

import asyncio
import secrets
import string
import threading
import time
import weakref
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any, Callable

if TYPE_CHECKING:
    from model_registry import CatalogView
    from telegram_formatter import CatalogRenderResult

#: Monotonic seconds after an automatic attempt starts before another may start.
AUTOMATIC_ATTEMPT_COOLDOWN_SECONDS = 60.0

#: A provider whose last success is *more* than this old triggers a refresh.
AUTOMATIC_REFRESH_AGE = timedelta(hours=24)


def utc_now() -> datetime:
    """Current aware UTC time (the default `/models` freshness clock)."""
    return datetime.now(timezone.utc)


def _parse_utc(value: str | None) -> datetime | None:
    """Parse an aware ISO-8601 timestamp, or return ``None`` when unusable."""
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed


def needs_automatic_refresh(view: CatalogView, now: datetime) -> bool:
    """Whether a plain `/models` open should refresh every configured provider.

    True only with configured providers, and then exactly when the cached
    inventory is empty or any provider has no usable last-success timestamp
    or last succeeded more than 24 hours before ``now``. Cache revision and
    file age are deliberately ignored.
    """
    if not view.providers:
        return False
    if not view.models:
        return True
    for state in view.providers:
        last_success = _parse_utc(state.last_success_at)
        if last_success is None or now - last_success > AUTOMATIC_REFRESH_AGE:
            return True
    return False


class AutomaticRefreshGate:
    """Process-local monotonic cooldown for automatic `/models` refresh attempts.

    One attempt may start per cooldown window, measured from each attempt's
    start regardless of its outcome; manual refresh never consults the gate.
    """

    def __init__(
        self,
        *,
        clock: Callable[[], float] = time.monotonic,
        cooldown_seconds: float = AUTOMATIC_ATTEMPT_COOLDOWN_SECONDS,
    ) -> None:
        """Bind the monotonic clock and cooldown length."""
        self._clock = clock
        self._cooldown = cooldown_seconds
        self._lock = threading.Lock()
        self._last_start: float | None = None

    def try_reserve(self) -> bool:
        """Reserve an automatic attempt now; ``False`` while the cooldown runs."""
        with self._lock:
            now = self._clock()
            if self._last_start is not None and now - self._last_start < self._cooldown:
                return False
            self._last_start = now
            return True


def refresh_gate(iface: Any) -> AutomaticRefreshGate:
    """Return the interface's automatic-refresh gate, creating it on first use."""
    gate = getattr(iface, "models_refresh_gate", None)
    if gate is None:
        gate = AutomaticRefreshGate()
        iface.models_refresh_gate = gate
    return gate


#: Callback-data prefix for opaque page-navigation controls.
NAV_CALLBACK_PREFIX = "modelsnav:"

#: Seconds a catalog message's browse state stays usable.
DEFAULT_BROWSE_TTL_SECONDS = 900.0

#: Bound on concurrently remembered catalog messages.
DEFAULT_BROWSE_MAX_ENTRIES = 64

_MAX_CALLBACK_BYTES = 64
_TOKEN_CHARS = frozenset(string.ascii_letters + string.digits + "-_")


@dataclass(frozen=True)
class CatalogSnapshot:
    """One captured, sanitized catalog view plus the notices shown with it."""

    view: CatalogView
    refresh_failed: bool = False
    refresh_not_saved: bool = False
    cache_notice: str | None = None
    selection_notice: str | None = None

    def render(self, start: int = 0) -> CatalogRenderResult:
        """Render the page that begins at ``start`` from this snapshot only."""
        from telegram_formatter import render_models_catalog

        return render_models_catalog(
            self.view, refresh_failed=self.refresh_failed, refresh_not_saved=self.refresh_not_saved,
            cache_notice=self.cache_notice, selection_notice=self.selection_notice, start=start,
        )


@dataclass
class BrowseState:
    """Browse state of one catalog message, scoped to its owner, chat and message."""

    snapshot: CatalogSnapshot
    user_id: int
    chat_id: int
    issued_at: float
    message_id: int | None = None
    #: Recorded page start offsets; ``starts[i]`` begins page ``i``.
    starts: list[int] = field(default_factory=lambda: [0])

    def record_page(self, index: int, result: CatalogRenderResult) -> None:
        """Remember where the page after ``index`` begins, if there is one."""
        if result.end < len(self.snapshot.view.models) and len(self.starts) == index + 1:
            self.starts.append(result.end)


def nav_callback(token: str, page: int) -> str:
    """Opaque navigation callback data for ``page`` of the state behind ``token``."""
    return f"{NAV_CALLBACK_PREFIX}{token}:{page}"


def parse_nav_callback(data: object) -> tuple[str, int] | None:
    """Return ``(token, page)`` from navigation callback data, or ``None``."""
    # Payloads are ASCII by construction; checking that first keeps malformed
    # input (surrogates, non-ASCII digits) from raising in encode() or int().
    if not isinstance(data, str) or not data.isascii() or len(data) > _MAX_CALLBACK_BYTES:
        return None
    if not data.startswith(NAV_CALLBACK_PREFIX):
        return None
    token, sep, page = data[len(NAV_CALLBACK_PREFIX):].partition(":")
    if not sep or not token or not _TOKEN_CHARS.issuperset(token) or not page.isdigit():
        return None
    return token, int(page)


class BrowseStore:
    """Bounded, expiring, in-memory browse states for open `/models` messages.

    Not durable: a restart, expiry or eviction makes navigation ask the owner
    to reopen `/models`. Rejections are indistinguishable to callers.
    """

    def __init__(
        self,
        *,
        ttl_seconds: float = DEFAULT_BROWSE_TTL_SECONDS,
        max_entries: int = DEFAULT_BROWSE_MAX_ENTRIES,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Bind the expiry, the size bound and the monotonic clock."""
        self.ttl_seconds = ttl_seconds
        self._max_entries = max_entries
        self._clock = clock
        self._lock = threading.Lock()
        self._states: dict[str, BrowseState] = {}

    def open(self, snapshot: CatalogSnapshot, *, user_id: int, chat_id: int) -> tuple[str, BrowseState]:
        """Create unbound browse state for a new catalog message; evicts the oldest past the bound."""
        token = secrets.token_urlsafe(16)
        state = BrowseState(snapshot, user_id, chat_id, self._clock())
        with self._lock:
            self._states[token] = state
            while len(self._states) > self._max_entries:
                self._states.pop(next(iter(self._states)))
        return token, state

    def bind(self, token: str, message_id: int) -> None:
        """Attach the sent message's id; replaces any older state for that message."""
        with self._lock:
            state = self._states.get(token)
            if state is None:
                return
            for other, existing in list(self._states.items()):
                if other != token and existing.chat_id == state.chat_id and existing.message_id == message_id:
                    del self._states[other]
            state.message_id = message_id

    def release_message(self, chat_id: int, message_id: int) -> None:
        """Forget browse state of a message whose catalog was replaced (e.g. by a selection)."""
        with self._lock:
            for token, existing in list(self._states.items()):
                if existing.chat_id == chat_id and existing.message_id == message_id:
                    del self._states[token]

    def lookup(self, token: str, *, user_id: int, chat_id: int, message_id: int) -> BrowseState | None:
        """Return the live state when the caller is its owner in its chat and message."""
        with self._lock:
            state = self._states.get(token)
            if state is None:
                return None
            if self._clock() - state.issued_at >= self.ttl_seconds:
                del self._states[token]
                return None
        if (state.user_id, state.chat_id, state.message_id) != (user_id, chat_id, message_id):
            return None
        return state


def browse_store(iface: Any) -> BrowseStore:
    """Return the interface's browse store, creating it on first use."""
    store = getattr(iface, "models_browse", None)
    if store is None:
        store = BrowseStore()
        iface.models_browse = store
    return store


class MessageGate:
    """Serializes edits of one catalog message and orders replacing edits.

    ``lock`` makes validate-then-edit atomic against other edits of the same
    message. Replacing edits (refresh, selection) take a ticket when tapped;
    one may only edit when no later-tapped replacing edit has already landed.
    """

    def __init__(self) -> None:
        """Start with no tickets issued or applied."""
        self.lock = asyncio.Lock()
        self._issued = 0
        self._applied = 0

    def issue(self) -> int:
        """Take the next ticket for a replacing edit (call when the tap arrives)."""
        self._issued += 1
        return self._issued

    def may_apply(self, ticket: int) -> bool:
        """Whether ``ticket``'s edit is still newer than the last applied one."""
        return ticket > self._applied

    def applied(self, ticket: int) -> None:
        """Record that ``ticket``'s edit landed on the message."""
        self._applied = max(self._applied, ticket)


class MessageCoordinator:
    """Per-(chat, message) gates that live only while some handler holds them.

    Gates are weakly held, so the map is bounded by in-flight callbacks and
    entries vanish as soon as the last handler for a message finishes.
    """

    def __init__(self) -> None:
        """Create an empty gate map."""
        self._lock = threading.Lock()
        self._gates: weakref.WeakValueDictionary[tuple[int, int], MessageGate] = weakref.WeakValueDictionary()

    def gate(self, chat_id: int, message_id: int) -> MessageGate:
        """Return the live gate for this message, creating it when none is held."""
        with self._lock:
            gate = self._gates.get((chat_id, message_id))
            if gate is None:
                gate = MessageGate()
                self._gates[(chat_id, message_id)] = gate
            return gate


def message_coordinator(iface: Any) -> MessageCoordinator:
    """Return the interface's message coordinator, creating it on first use."""
    coordinator = getattr(iface, "models_message_gates", None)
    if coordinator is None:
        coordinator = MessageCoordinator()
        iface.models_message_gates = coordinator
    return coordinator
