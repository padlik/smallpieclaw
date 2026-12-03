"""Behavior tests for the public models.dev catalog service (task 2.3)."""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from types import MappingProxyType

import pytest

from models_dev_cache import CachedSnapshot, ModelsDevCache
from models_dev_catalog import ModelsDevCatalog
from models_dev_fetch import FetchResult, PreviousSnapshot
from models_dev_schema import PublicCatalog, PublicModelMetadata, PublicProvider


def catalog(*model_ids: str, provider: str = "acme") -> PublicCatalog:
    """Build a one-provider public catalog with the given model ids."""
    models = {m: PublicModelMetadata(context_tokens=1000) for m in model_ids}
    return PublicCatalog(MappingProxyType({provider: PublicProvider(provider, MappingProxyType(models))}))


class ScriptedFetch:
    """Injectable fetch boundary recording the previous snapshot it received."""

    def __init__(self, *results: FetchResult) -> None:
        """Queue the results returned by successive calls."""
        self.results = list(results)
        self.previous: list[PreviousSnapshot | None] = []

    def __call__(self, previous: PreviousSnapshot | None) -> FetchResult:
        """Record ``previous`` and return the next queued result."""
        self.previous.append(previous)
        return self.results.pop(0)


def _no_fetch(_previous: PreviousSnapshot | None) -> FetchResult:
    """Fail the test if construction ever fetches."""
    raise AssertionError("construction must not fetch")


def test_construction_loads_cache_without_fetching(tmp_path: Path) -> None:
    """Construction loads the cached snapshot (any age) and never fetches."""
    cache = ModelsDevCache(tmp_path / "md.json")
    assert cache.write(CachedSnapshot(catalog("a"), 5.0, '"e1"'))
    service = ModelsDevCatalog(cache, fetch=_no_fetch)
    assert service.snapshot() == CachedSnapshot(catalog("a"), 5.0, '"e1"')


def test_missing_cache_has_no_snapshot(tmp_path: Path) -> None:
    """A missing cache leaves the public snapshot unknown."""
    service = ModelsDevCatalog(ModelsDevCache(tmp_path / "md.json"), fetch=_no_fetch)
    assert service.snapshot() is None


def test_updated_fetch_replaces_snapshot_persists_and_drops_removed(tmp_path: Path) -> None:
    """An update sends the previous ETag, replaces the snapshot wholesale and persists it."""
    cache = ModelsDevCache(tmp_path / "md.json")
    cache.write(CachedSnapshot(catalog("old", "kept"), 1.0, '"e1"'))
    fetch = ScriptedFetch(FetchResult("updated", catalog("kept"), '"e2"'))
    service = ModelsDevCatalog(cache, fetch=fetch, clock=lambda: 42.0)
    service.refresh()
    assert fetch.previous == [PreviousSnapshot(catalog("old", "kept"), '"e1"')]
    expected = CachedSnapshot(catalog("kept"), 42.0, '"e2"')
    assert service.snapshot() == expected
    assert cache.load() == expected


@pytest.mark.parametrize("status", ["failed", "not_modified"])
def test_retained_outcomes_keep_snapshot_and_cache_bytes(tmp_path: Path, status: str) -> None:
    """Failed and not-modified fetches keep the snapshot and leave cache bytes untouched."""
    cache = ModelsDevCache(tmp_path / "md.json")
    cache.write(CachedSnapshot(catalog("a"), 1.0, '"e1"'))
    before = cache.path.read_bytes()
    service = ModelsDevCatalog(
        cache, fetch=ScriptedFetch(FetchResult(status, catalog("a"), '"e1"')), clock=lambda: 9.0
    )
    service.refresh()
    assert service.snapshot() == CachedSnapshot(catalog("a"), 1.0, '"e1"')
    assert cache.path.read_bytes() == before


def test_updated_snapshot_stays_usable_when_cache_write_fails(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A valid update stays usable in memory when the cache write fails."""
    blocker = tmp_path / "file"
    blocker.write_text("x")
    cache = ModelsDevCache(blocker / "md.json")  # parent is a file: write fails
    service = ModelsDevCatalog(
        cache, fetch=ScriptedFetch(FetchResult("updated", catalog("a"), None)), clock=lambda: 3.0
    )
    with caplog.at_level(logging.WARNING):
        service.refresh()
    assert service.snapshot() == CachedSnapshot(catalog("a"), 3.0, None)


def test_older_overlapping_refresh_cannot_overwrite_newer_result(tmp_path: Path) -> None:
    """A late older refresh never overwrites a newer published result."""
    cache = ModelsDevCache(tmp_path / "md.json")
    entered, release = threading.Event(), threading.Event()
    calls = 0

    def fetch(_previous: PreviousSnapshot | None) -> FetchResult:
        """Block the first (older) call until released; answer later calls at once."""
        nonlocal calls
        calls += 1
        if calls == 1:
            entered.set()
            assert release.wait(5)
            return FetchResult("updated", catalog("older"), None)
        return FetchResult("updated", catalog("newer"), None)

    service = ModelsDevCatalog(cache, fetch=fetch, clock=lambda: 1.0)
    older = threading.Thread(target=service.refresh)
    older.start()
    assert entered.wait(5)
    service.refresh()  # newer invocation completes first, without waiting on the older fetch
    release.set()
    older.join(5)
    assert not older.is_alive()
    assert service.snapshot() == CachedSnapshot(catalog("newer"), 1.0, None)
    assert cache.load() == CachedSnapshot(catalog("newer"), 1.0, None)


# --- Panel fix round 1 (LOW3): slow persistence outside the snapshot critical section ---


class _BlockingCache(ModelsDevCache):
    """Real cache whose first write blocks until released (fake slow fsync)."""

    def __init__(self, path: Path) -> None:
        """Bind the path and create the block/entered events."""
        super().__init__(path)
        self.entered = threading.Event()
        self.release = threading.Event()
        self.blocked_once = False

    def write(self, snapshot: CachedSnapshot) -> bool:
        """Block the first write until released, then write for real."""
        if not self.blocked_once:
            self.blocked_once = True
            self.entered.set()
            assert self.release.wait(5)
        return super().write(snapshot)


def test_snapshot_reads_do_not_block_on_slow_cache_write(tmp_path: Path) -> None:
    """The new snapshot is published before persistence and readable while it blocks."""
    cache = _BlockingCache(tmp_path / "md.json")
    service = ModelsDevCatalog(
        cache, fetch=ScriptedFetch(FetchResult("updated", catalog("a"), '"e1"')), clock=lambda: 7.0
    )
    worker = threading.Thread(target=service.refresh)
    worker.start()
    try:
        assert cache.entered.wait(5)
        reader: list[CachedSnapshot | None] = []
        probe = threading.Thread(target=lambda: reader.append(service.snapshot()))
        probe.start()
        probe.join(2)
        assert not probe.is_alive(), "snapshot() blocked behind the cache write"
        assert reader == [CachedSnapshot(catalog("a"), 7.0, '"e1"')]
    finally:
        cache.release.set()
        worker.join(5)
    assert cache.load() == CachedSnapshot(catalog("a"), 7.0, '"e1"')


def test_overlapping_refresh_older_cache_write_never_wins(tmp_path: Path) -> None:
    """An older refresh blocked in persistence cannot overwrite a newer refresh's cache."""
    cache = _BlockingCache(tmp_path / "md.json")
    results = iter([
        FetchResult("updated", catalog("old"), '"e1"'),
        FetchResult("updated", catalog("new"), '"e2"'),
    ])
    service = ModelsDevCatalog(cache, fetch=lambda previous: next(results), clock=lambda: 1.0)
    older = threading.Thread(target=service.refresh)
    older.start()
    assert cache.entered.wait(5)  # older is publishing/persisting and blocked
    newer = threading.Thread(target=service.refresh)
    newer.start()
    newer.join(0.5)  # newer may wait for the persistence turn, but snapshot stays readable
    assert service.snapshot() == CachedSnapshot(catalog("new"), 1.0, '"e2"')
    cache.release.set()
    older.join(5)
    newer.join(5)
    assert not older.is_alive() and not newer.is_alive()
    assert service.snapshot() == CachedSnapshot(catalog("new"), 1.0, '"e2"')
    assert cache.load() == CachedSnapshot(catalog("new"), 1.0, '"e2"')
