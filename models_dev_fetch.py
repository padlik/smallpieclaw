"""Dedicated credential-free fetch of the public models.dev catalog.

The fetch reads one fixed HTTPS URL with a private ``httpx.Client`` that has no
ambient environment, cookies, authorization or redirects, so no configured
identity, endpoint, credential or user data can reach models.dev. Cache
persistence and registry publication are owned by callers.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

import httpx

from models_dev_schema import ModelsDevDecodeError, PublicCatalog, decode_catalog, valid_etag

logger = logging.getLogger(__name__)

MODELS_DEV_URL = "https://models.dev/api.json"
_USER_AGENT = "smallpieclaw-models-catalog"
MAX_DECODED_BYTES = 16 * 1024 * 1024
DEADLINE_SECONDS = 15.0


@dataclass(frozen=True)
class PreviousSnapshot:
    """The last valid decoded snapshot and the ETag it was served with, if any."""

    catalog: PublicCatalog
    etag: str | None = None


@dataclass(frozen=True)
class FetchResult:
    """Outcome of one fetch.

    ``updated`` carries a newly validated catalog and its optional ETag;
    ``not_modified`` and ``failed`` carry the previous snapshot unchanged
    (``catalog`` is ``None`` when there was none).
    """

    status: Literal["updated", "not_modified", "failed"]
    catalog: PublicCatalog | None
    etag: str | None


def fetch_public_catalog(
    previous: PreviousSnapshot | None = None,
    *,
    transport: httpx.BaseTransport | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> FetchResult:
    """Fetch, bound and decode the public catalog; never raises for fetch/decode failures.

    ``transport`` exists for mocked tests only; the client itself is always
    private, so no caller headers, cookies or auth can be attached. ``clock``
    is a monotonic clock used for the total cooperative deadline.
    """
    deadline = _Deadline(clock, clock() + DEADLINE_SECONDS)
    try:
        catalog, etag = _fetch(previous, transport, deadline)
    except _FetchFailed as failure:
        logger.warning("models.dev catalog refresh failed: %s", failure.reason)
        return _retained("failed", previous)
    if catalog is None:
        return _retained("not_modified", previous)
    return FetchResult("updated", catalog, etag)


class _FetchFailed(Exception):
    """Internal failure carrying only a fixed, safe reason label."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _retained(
    status: Literal["not_modified", "failed"], previous: PreviousSnapshot | None
) -> FetchResult:
    """Return a result that carries the previous snapshot unchanged."""
    if previous is None:
        return FetchResult(status, None, None)
    return FetchResult(status, previous.catalog, previous.etag)


@dataclass(frozen=True)
class _Deadline:
    """A total deadline checked cooperatively between blocking steps."""

    clock: Callable[[], float]
    at: float

    def check(self) -> None:
        """Fail once the total deadline has passed."""
        if self.clock() > self.at:
            raise _FetchFailed("deadline exceeded")


def _fetch(
    previous: PreviousSnapshot | None,
    transport: httpx.BaseTransport | None,
    deadline: _Deadline,
) -> tuple[PublicCatalog | None, str | None]:
    """Perform the request; return ``(None, None)`` for an accepted 304."""
    headers = {
        "User-Agent": _USER_AGENT,
        "Accept": "application/json",
        "Accept-Encoding": "identity",
    }
    previous_etag = previous.etag if previous is not None else None
    if valid_etag(previous_etag):  # defense in depth: header encoding cannot fail
        headers["If-None-Match"] = previous_etag
    try:
        with httpx.Client(
            transport=transport,
            follow_redirects=False,
            trust_env=False,
            timeout=DEADLINE_SECONDS,
        ) as client:
            with client.stream("GET", MODELS_DEV_URL, headers=headers) as response:
                deadline.check()
                status = response.status_code
                etag = response.headers.get("ETag")
                if not valid_etag(etag):
                    etag = None  # unusable validator: drop it, keep the catalog
                if (
                    status == 200
                    and response.headers.get("Content-Encoding", "identity")
                    .strip()
                    .lower()
                    != "identity"
                ):
                    raise _FetchFailed("unsupported content encoding")
                body = _read_bounded(response, deadline) if status == 200 else b""
    except (httpx.HTTPError, httpx.StreamError):  # StreamError is not an HTTPError
        raise _FetchFailed("transport error") from None
    if status == 304:
        if previous is None:
            raise _FetchFailed("unexpected not-modified response")
        return None, None
    if status != 200:
        raise _FetchFailed(f"HTTP status {status}")
    try:
        document = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise _FetchFailed("malformed JSON") from None
    try:
        catalog = decode_catalog(document)
    except ModelsDevDecodeError:
        raise _FetchFailed("invalid catalog") from None
    deadline.check()
    return catalog, etag


def _read_bounded(response: httpx.Response, deadline: _Deadline) -> bytes:
    """Read the raw identity body, checking deadline and size bound on every raw read."""
    chunks: list[bytes] = []
    total = 0
    stream = response.stream
    if not isinstance(stream, httpx.SyncByteStream):
        raise _FetchFailed("unsupported response stream")
    for chunk in stream:  # raw transport reads, including empty ones
        deadline.check()
        total += len(chunk)
        if total > MAX_DECODED_BYTES:
            raise _FetchFailed("response too large")
        chunks.append(chunk)
    deadline.check()
    return b"".join(chunks)
