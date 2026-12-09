"""mcp_uncertainty.py
-------------------
Workflow-owned MCP uncertainty state (ADR-0054).

One :class:`McpUncertainty` handle belongs to one workflow owner: an operator
turn (shared with its turn-owned child work, plan steps and diagnostics) or a
scheduled/independent background run (its own handle). The handle is an
in-memory, thread-safe latch plus a registry of that owner's live MCP requests.

Only MCP request settlement (``mcp_client``) latches the handle; nothing a
model, tool result body, trace, result string, scheduling label or
model-authored field contains can set or clear it. There is no unlatch.
"""

from __future__ import annotations

import threading
from typing import Protocol


class OwnedMcpRequest(Protocol):
    """A live MCP request registered with its workflow owner."""

    cancel_event: object | None
    """The workflow branch's cancellation signal this request was made under.

    Scopes a cancellation-time resolve to exactly the requests of one child
    or one plan: a request belongs to the branch whose cancel signal it
    carries (a plan step's plan event, a child's own event, or the turn's
    event for the turn's direct calls).
    """

    def abandon(self, reason: str) -> None:
        """Withdraw the request if unsent, otherwise settle it as may have run."""


class McpUncertainty:
    """Thread-safe, owner-scoped MCP may-have-run latch and live-request registry."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._latched = False
        self._live: set[OwnedMcpRequest] = set()

    @property
    def latched(self) -> bool:
        """Return whether an MCP call of this owner settled as may have run."""
        with self._lock:
            return self._latched

    def _latch_from_settlement(self) -> None:
        """Latch uncertainty. Called only by MCP request settlement."""
        with self._lock:
            self._latched = True

    @property
    def live_requests(self) -> int:
        """Return how many of this owner's MCP requests are not yet retired."""
        with self._lock:
            return len(self._live)

    def register(self, request: OwnedMcpRequest) -> None:
        """Register a live request before it is submitted to the MCP loop."""
        with self._lock:
            self._live.add(request)

    def unregister(self, request: OwnedMcpRequest) -> None:
        """Forget a request once it has been locally retired."""
        with self._lock:
            self._live.discard(request)

    def resolve(self, reason: str = "owner cancelled", *, scope_event=None) -> None:
        """Resolve this owner's live requests on cancellation or abandonment.

        Unsent requests are withdrawn (not dispatched); dispatched requests
        without a definitive reply settle as may have run, which latches this
        handle. Other owners' requests are untouched. A waiter that merely
        polls a child must not call this. No lock is held while resolving.

        With *scope_event*, only the requests made under that cancellation
        signal are resolved — exactly the live requests of one supervised
        child or one plan — so cancelling one branch never abandons another
        branch's in-flight calls. Without it, every live request of this
        owner is resolved: the whole-owner cleanup of an ending turn or plan,
        where no request of this handle is unrelated any more.
        """
        with self._lock:
            live = list(self._live)
        for request in live:
            if scope_event is None or request.cancel_event is scope_event:
                request.abandon(reason)
