"""Daemon graceful-stop coordination (drain-workers-before-teardown).

:class:`ShutdownRequest` is the one sticky, idempotent stop request for the
daemon process. Signal delivery only records it and wakes registered waiters;
no cleanup runs in signal context, and a repeated signal never escalates.
An independent watcher reports an overdue drain once, measured from the stop
request; it never forces an exit. :class:`OwnerDrain` closes every work
owner's admission before waiting on any of them.
"""

from __future__ import annotations

import logging
import signal
import threading
import time
from collections.abc import Callable, Sequence
from types import FrameType
from typing import Optional

logger = logging.getLogger(__name__)

# Internal visibility deadline for draining admitted work, in seconds from the
# stop request. Not a configuration key and not a safety timeout: when it
# passes the daemon only reports, then keeps waiting. Tests patch it.
_DRAIN_OVERDUE_SECONDS = 120.0

UNCONFIRMED_ERROR = (
    "Shutdown cannot confirm that admitted work has finished; the daemon keeps "
    "its lock and resources and is not stopping. End it through the service manager."
)


class DrainUnconfirmedError(RuntimeError):
    """A required admission or drain barrier failed: completion is unproven."""


OVERDUE_WARNING = (
    "Shutdown is overdue: admitted work is still running. New work stays "
    "refused and the daemon keeps waiting for it to finish; it has not stopped."
)


class ShutdownRequest:
    """Sticky, idempotent graceful stop request for the daemon.

    The first :meth:`request` records the monotonic request time and wakes
    every registered waker; later requests change nothing. Wakers must be
    non-blocking (for example ``loop.call_soon_threadsafe``).
    """

    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        """Create an unrequested stop request using *clock* (monotonic seconds)."""
        self._clock = clock
        self._requested_at: Optional[float] = None
        self._event = threading.Event()
        self._wakers: tuple[Callable[[], None], ...] = ()
        self._drained = threading.Event()
        self._overdue = threading.Event()
        self._overdue_watch: Optional[threading.Thread] = None
        self._watch_lock = threading.Lock()
        # Unconfirmed-drain hold: production never sets the release event.
        self._unconfirmed_reported = threading.Event()
        self._unconfirmed_release = threading.Event()

    @property
    def requested(self) -> bool:
        """True once a stop has been requested (never reset)."""
        return self._requested_at is not None

    @property
    def requested_at(self) -> Optional[float]:
        """Monotonic time of the first stop request, or None."""
        return self._requested_at

    def request(self) -> None:
        """Record the stop request once and wake waiters; later calls are no-ops.

        Safe in a signal handler: the request time is assigned before any lock
        is taken, so a nested repeated signal returns immediately.
        """
        if self._requested_at is not None:
            return
        self._requested_at = self._clock()
        self._event.set()
        for waker in self._wakers:
            self._wake(waker)

    def on_signal(self, signum: int, frame: Optional[FrameType]) -> None:
        """Signal handler: record the request only (no cleanup, no exit)."""
        del signum, frame
        self.request()

    def install_signal_handlers(self) -> None:
        """Route SIGTERM and SIGINT to :meth:`on_signal` (main thread only)."""
        signal.signal(signal.SIGTERM, self.on_signal)
        signal.signal(signal.SIGINT, self.on_signal)

    def add_waker(self, waker: Callable[[], None]) -> None:
        """Register a non-blocking *waker*; called at once if already requested."""
        self._wakers = (*self._wakers, waker)
        if self._requested_at is not None:
            self._wake(waker)

    def wait(self, timeout: Optional[float] = None) -> bool:
        """Block until a stop is requested; False on timeout."""
        return self._event.wait(timeout)

    def hold_unconfirmed(self) -> None:
        """Report an unconfirmed drain once, then block without tearing anything down.

        Used when a required barrier failed: the caller keeps its lock and
        resources and waits here until the process is ended externally.
        """
        with self._watch_lock:
            first = not self._unconfirmed_reported.is_set()
            self._unconfirmed_reported.set()
        if first:
            logger.error(UNCONFIRMED_ERROR)
        self._unconfirmed_release.wait()

    def mark_drained(self) -> None:
        """Record that all covered work has finished (ends the overdue watch)."""
        self._drained.set()

    @property
    def overdue(self) -> bool:
        """True once the overdue drain has been reported."""
        return self._overdue.is_set()

    def wait_overdue(self, timeout: Optional[float] = None) -> bool:
        """Block until the overdue drain is reported; False on timeout."""
        return self._overdue.wait(timeout)

    def start_overdue_watch(self) -> None:
        """Start the independent overdue watcher once (idempotent, not signal-safe).

        The watcher waits for the stop request, then for the drain until
        :data:`_DRAIN_OVERDUE_SECONDS` after the request time. If the drain
        has not finished by then it logs :data:`OVERDUE_WARNING` once; it
        never closes resources, releases locks or exits.
        """
        with self._watch_lock:
            if self._overdue_watch is not None:
                return
            thread = threading.Thread(
                target=self._watch_overdue, name="shutdown-overdue-watch", daemon=True,
            )
            self._overdue_watch = thread
        thread.start()

    def _watch_overdue(self) -> None:
        """Watcher body: report once if the drain misses the deadline."""
        self._event.wait()
        requested_at = self._requested_at
        assert requested_at is not None
        remaining = requested_at + _DRAIN_OVERDUE_SECONDS - self._clock()
        if self._drained.wait(max(0.0, remaining)):
            return
        logger.warning(OVERDUE_WARNING)
        self._overdue.set()

    @staticmethod
    def _wake(waker: Callable[[], None]) -> None:
        """Run one waker; a failing waker (e.g. a closed loop) never loses the request."""
        try:
            waker()
        except Exception:  # noqa: BLE001 — the request itself is already recorded
            pass


class OwnerDrain:
    """Close every owner's admission, request cancellation, then prove completion.

    Step kinds, run in this order and each at most once:

    * ``close`` — required, non-blocking admission closures;
    * ``cancel`` — best-effort cooperative cancellation (e.g. supervisor
      cancellation and queue terminalization), started on its own thread by
      :meth:`begin_cancellation` so no caller blocks on it;
    * ``best_effort`` — bounded joins whose failure is only logged;
    * ``wait`` — required completion proofs; each must return a truthy value.

    A failing required step, or a proof returning ``False``, leaves the drain
    unconfirmed: :meth:`wait_drained` raises :class:`DrainUnconfirmedError`
    (now and for every later caller) and :attr:`drained` stays ``False``.
    No lock is held while a step runs.
    """

    def __init__(
        self,
        *,
        close: Sequence[Callable[[], object]],
        wait: Sequence[Callable[[], object]],
        cancel: Sequence[Callable[[], object]] = (),
        best_effort: Sequence[Callable[[], object]] = (),
    ) -> None:
        """Bind the owner steps, each kind in order."""
        self._close = tuple(close)
        self._cancel = tuple(cancel)
        self._best_effort = tuple(best_effort)
        self._wait = tuple(wait)
        self._lock = threading.Lock()
        self._claimed: set[str] = set()
        self._closed = threading.Event()
        self._cancel_thread: Optional[threading.Thread] = None
        self._launch_decided = threading.Event()
        self._finished = threading.Event()
        self._confirmed = False
        self._failed = False

    @property
    def drained(self) -> bool:
        """True once every required step succeeded and every proof returned."""
        return self._finished.is_set() and self._confirmed

    def _claim(self, phase: str) -> bool:
        """Claim *phase* for the calling thread; False when already claimed."""
        with self._lock:
            if phase in self._claimed:
                return False
            self._claimed.add(phase)
            return True

    def close_admission(self) -> None:
        """Close every owner's admission once; concurrent callers wait for it."""
        if not self._claim("close"):
            self._closed.wait()
            return
        try:
            for step in self._close:
                self._required(step)
        finally:
            self._closed.set()

    def begin_cancellation(self) -> bool:
        """Close admission, then start best-effort cancellation on its own thread.

        Returns False when the cancellation thread could not be started; the
        caller must then start :meth:`wait_drained` promptly (it runs the
        cancellation itself) rather than wait on anything that needs it.
        """
        self.close_admission()
        if not self._claim("cancel"):
            return self._await_launch_outcome()
        thread = threading.Thread(
            target=self._run_cancellation, name="shutdown-cancellation", daemon=True,
        )
        try:
            _start_thread(thread)
        except Exception as exc:  # noqa: BLE001 — fall back to running it in wait_drained
            logger.warning(
                "Could not start shutdown cancellation thread (%s); it runs with the drain",
                type(exc).__name__,
            )
            return False
        else:
            self._cancel_thread = thread  # recorded only once it has actually started
            return True
        finally:
            # Publish the outcome (success or failure) to concurrent callers.
            self._launch_decided.set()

    def _await_launch_outcome(self) -> bool:
        """Wait for the claiming caller's launch decision and return it.

        The wait covers only ``Thread.start`` in the claiming caller, never
        worker I/O, so it is safe on the Telegram loop.
        """
        self._launch_decided.wait()
        return self._cancel_thread is not None

    def wait_drained(self) -> None:
        """Run the drain once (blocking); raise if completion is unproven."""
        self.begin_cancellation()
        if self._claim("wait"):
            try:
                thread = self._cancel_thread
                if thread is not None:
                    thread.join()
                else:
                    # The cancellation thread never started: run it here, on
                    # the draining thread (never on the Telegram loop).
                    self._run_cancellation()
                for step in self._best_effort:
                    self._best(step)
                for step in self._wait:
                    self._required(step)
                self._confirmed = not self._failed
            finally:
                self._finished.set()
        else:
            self._finished.wait()
        if not self._confirmed:
            raise DrainUnconfirmedError(UNCONFIRMED_ERROR)

    def _run_cancellation(self) -> None:
        """Run every best-effort cancellation step once."""
        for step in self._cancel:
            self._best(step)

    def _required(self, step: Callable[[], object]) -> None:
        """Run a required step; a fault or a False proof marks the drain unconfirmed."""
        try:
            result = step()
        except Exception as exc:  # noqa: BLE001 — recorded as unproven completion
            self._failed = True
            logger.error("Required shutdown step %s failed (%s)", _step_name(step), type(exc).__name__)
            return
        if result is False:
            self._failed = True
            logger.error("Required shutdown step %s did not confirm completion", _step_name(step))

    @staticmethod
    def _best(step: Callable[[], object]) -> None:
        """Run a best-effort step; a fault is logged and the drain continues."""
        try:
            step()
        except Exception as exc:  # noqa: BLE001 — best effort only
            logger.warning("Best-effort shutdown step %s failed (%s)", _step_name(step), type(exc).__name__)


def _start_thread(thread: threading.Thread) -> None:
    """Start *thread* (test seam for launch failure)."""
    thread.start()


def _step_name(step: Callable[[], object]) -> str:
    """Return a stable, non-sensitive name for a drain step."""
    return getattr(step, "__qualname__", None) or type(step).__name__
