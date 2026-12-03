"""Public models.dev catalog service: independent cache plus one fetch per refresh.

The service owns the public snapshot only. It loads the independent cache at
construction (no network), fetches once per :meth:`ModelsDevCatalog.refresh`
call through an injectable credential-free boundary, and publishes accepted
results in invocation order so an older overlapping refresh never overwrites
a newer one. Failures are warning-only (logged by the fetch/cache leaves) and
keep the last good snapshot. Nothing here touches provider state, selections
or run pins.
"""

from __future__ import annotations

import threading
import time
from typing import Callable

from models_dev_cache import CachedSnapshot, ModelsDevCache
from models_dev_fetch import FetchResult, PreviousSnapshot, fetch_public_catalog

Fetcher = Callable[[PreviousSnapshot | None], FetchResult]


class ModelsDevCatalog:
    """Own the current public snapshot, its cache and its refresh ordering."""

    def __init__(
        self,
        cache: ModelsDevCache,
        *,
        fetch: Fetcher = fetch_public_catalog,
        clock: Callable[[], float] = time.time,
    ) -> None:
        """Load the cached snapshot (any age) without contacting the network."""
        self._cache = cache
        self._fetch = fetch
        self._clock = clock
        self._lock = threading.Lock()
        # Serializes slow persistence only; never held while publishing or reading.
        self._write_lock = threading.Lock()
        self._started = 0
        self._published = 0
        self._snapshot = cache.load()

    def snapshot(self) -> CachedSnapshot | None:
        """Return the current immutable public snapshot, or ``None`` when unknown."""
        with self._lock:
            return self._snapshot

    def refresh(self) -> None:
        """Fetch once outside the lock and publish only if no newer refresh already did.

        A valid updated catalog replaces the snapshot (removed entries are
        dropped) and stays usable even when the cache write fails. Persistence
        runs after publication, outside the snapshot lock, and is skipped when a
        newer refresh has already published, so an older write never wins.
        """
        with self._lock:
            self._started += 1
            generation = self._started
            current = self._snapshot
        previous = None if current is None else PreviousSnapshot(current.catalog, current.etag)
        result = self._fetch(previous)
        if result.status != "updated" or result.catalog is None:
            return
        snapshot = CachedSnapshot(result.catalog, self._clock(), result.etag)
        with self._lock:
            if generation < self._published:
                return
            self._published = generation
            self._snapshot = snapshot
        with self._write_lock:
            with self._lock:
                if generation != self._published:
                    return  # a newer refresh published; its own write follows
            self._cache.write(snapshot)
