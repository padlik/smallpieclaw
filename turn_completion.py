"""Await admitted session work to completion despite waiter cancellation.

Telegram session admission must outlive cancellation of the coroutine that
admitted the work: the gate owner keeps waiting for the actual worker and its
cleanup, then re-raises the recorded cancellation.  Daemon-wide teardown is
out of scope; this covers cancellation of an individual waiter.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Optional, TypeVar

T = TypeVar("T")

logger = logging.getLogger(__name__)


async def await_to_completion(work: "asyncio.Future[T]") -> T:
    """Wait for ``work`` to finish without letting waiter cancellation stop it.

    Cancelling the waiter (any number of times) is recorded and the same
    ``work`` is awaited again; once it finishes, the first caught
    ``asyncio.CancelledError`` is re-raised.  A work failure hidden by that
    cancellation is logged; ``KeyboardInterrupt``/``SystemExit`` from the work
    always propagate.  Without waiter cancellation, ``work``'s result is
    returned or its exception (including its own cancellation) propagates.
    """
    first_cancel: Optional[asyncio.CancelledError] = None
    while not work.done():
        try:
            # asyncio.wait never cancels ``work`` or consumes its outcome, so a
            # cancelled waiter neither interrupts the work nor leaves its
            # exception reported as unretrieved (unlike asyncio.shield).
            await asyncio.wait((work,))
        except asyncio.CancelledError as exc:
            if first_cancel is None:
                first_cancel = exc
    if first_cancel is None:
        return work.result()
    if not work.cancelled():
        error = work.exception()  # also marks the exception as retrieved
        if error is not None and not isinstance(error, Exception):
            raise error
        if error is not None:
            logger.warning(
                "Admitted work failed after its waiter was cancelled", exc_info=error,
            )
    raise first_cancel
