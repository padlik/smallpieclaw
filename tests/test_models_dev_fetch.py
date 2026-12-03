"""Mocked-transport tests for the credential-free models.dev public catalog fetch."""

import json
import logging
from collections.abc import Callable, Iterator
from pathlib import Path

import httpx
import pytest

from models_dev_fetch import (
    MODELS_DEV_URL,
    FetchResult,
    PreviousSnapshot,
    fetch_public_catalog,
)
from models_dev_schema import decode_catalog

FIXTURE = (
    Path(__file__).parent
    / "fixtures"
    / "models_dev"
    / "public_snapshot_2026-12-01.json"
)
BODY = FIXTURE.read_bytes()


def _transport(
    handler: Callable[[httpx.Request], httpx.Response], seen: list[httpx.Request]
) -> httpx.MockTransport:
    """Return a mock transport recording every request it receives."""

    def record(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    return httpx.MockTransport(record)


def _raw_response(
    status: int, content: bytes = b"", headers: dict[str, str] | None = None
) -> httpx.Response:
    """Return a response whose body is streamed like a real network response, not preloaded."""
    return httpx.Response(status, headers=headers, stream=httpx.ByteStream(content))


def _previous(etag: str | None = '"abc"') -> PreviousSnapshot:
    """Return a valid prior snapshot built from the checked-in fixture."""
    return PreviousSnapshot(catalog=decode_catalog(json.loads(BODY)), etag=etag)


def test_success_decodes_fixed_url_body() -> None:
    """A 200 response is decoded through decode_catalog and carries its ETag."""
    seen: list[httpx.Request] = []
    result = fetch_public_catalog(
        transport=_transport(
            lambda r: _raw_response(200, content=BODY, headers={"ETag": '"v1"'}), seen
        )
    )
    assert result.status == "updated"
    assert result.catalog == decode_catalog(json.loads(BODY))
    assert result.etag == '"v1"'
    assert (
        [str(r.url) for r in seen]
        == [MODELS_DEV_URL]
        == ["https://models.dev/api.json"]
    )
    assert seen[0].method == "GET"


def test_no_ambient_credentials_or_conditional_header_without_snapshot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without a prior snapshot nothing but fixed public headers is sent."""
    monkeypatch.setenv("HTTPS_PROXY", "http://user:secret@proxy.invalid:1")
    monkeypatch.setenv("SSL_CERT_FILE", "/nonexistent")
    monkeypatch.setenv("NETRC", "/nonexistent")
    seen: list[httpx.Request] = []
    fetch_public_catalog(
        transport=_transport(lambda r: _raw_response(200, content=BODY), seen)
    )
    headers = {k.lower() for k in seen[0].headers}
    assert headers <= {"host", "accept", "accept-encoding", "connection", "user-agent"}
    assert seen[0].headers["user-agent"] == "smallpieclaw-models-catalog"
    assert seen[0].url.userinfo == b""


def test_valid_snapshot_sends_if_none_match_and_304_retains_it() -> None:
    """A valid snapshot with an ETag is revalidated; 304 keeps it unchanged."""
    seen: list[httpx.Request] = []
    previous = _previous('"abc"')
    result = fetch_public_catalog(
        previous, transport=_transport(lambda r: httpx.Response(304), seen)
    )
    assert seen[0].headers["if-none-match"] == '"abc"'
    assert result == FetchResult("not_modified", previous.catalog, '"abc"')


SECRET = "sk-secret-token-123"


def _raise(request: httpx.Request) -> httpx.Response:
    """Simulate a transport error whose message contains sensitive text."""
    raise httpx.ConnectError(f"boom {SECRET} {request.url}")


FAILURES: dict[str, Callable[[httpx.Request], httpx.Response]] = {
    "redirect": lambda r: httpx.Response(
        302, headers={"Location": f"https://evil.invalid/?{SECRET}"}
    ),
    "server_error": lambda r: _raw_response(500, content=SECRET.encode()),
    "malformed_json": lambda r: _raw_response(200, content=b"{" + SECRET.encode()),
    "invalid_catalog": lambda r: _raw_response(200, content=b"{}"),
    "bad_utf8": lambda r: _raw_response(200, content=b"\xff\xfe\x00"),
    "transport_error": _raise,
}


def _component(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    """Records from the fetch component only (other loggers, e.g. httpx, may be active)."""
    return [r for r in caplog.records if r.name == "models_dev_fetch"]


@pytest.mark.parametrize(
    "previous", [None, _previous()], ids=["no_snapshot", "snapshot"]
)
@pytest.mark.parametrize("name", sorted(FAILURES))
def test_failures_retain_last_good_and_log_sanitized_warning(
    name: str, previous: PreviousSnapshot | None, caplog: pytest.LogCaptureFixture
) -> None:
    """Every failure keeps the previous snapshot and logs one fixed, secret-free warning."""
    seen: list[httpx.Request] = []
    with caplog.at_level("DEBUG", logger="models_dev_fetch"):
        result = fetch_public_catalog(
            previous, transport=_transport(FAILURES[name], seen)
        )
    assert len(seen) == 1, "redirects must not be followed"
    expected_catalog = previous.catalog if previous else None
    expected_etag = previous.etag if previous else None
    assert result == FetchResult("failed", expected_catalog, expected_etag)
    records = _component(caplog)
    assert [r.levelname for r in records] == ["WARNING"]
    text = "\n".join(r.getMessage() for r in records) + repr(
        [(r.args, r.exc_info) for r in records]
    )
    assert (
        SECRET not in text and "evil" not in text and "models.dev/api.json" not in text
    )
    assert len(records[0].getMessage()) <= 200


def test_304_without_snapshot_is_a_failure(caplog: pytest.LogCaptureFixture) -> None:
    """A 304 cannot be accepted when there is no valid snapshot to retain."""
    result = fetch_public_catalog(
        transport=_transport(lambda r: httpx.Response(304), [])
    )
    assert result == FetchResult("failed", None, None)
    assert [r.levelname for r in _component(caplog)] == ["WARNING"]


LIMIT = 16 * 1024 * 1024


def _padded(size: int) -> bytes:
    """Return a valid catalog JSON document padded with whitespace to ``size`` bytes."""
    return BODY + b" " * (size - len(BODY))


class _CountingStream(httpx.SyncByteStream):
    """A response stream that records how many chunks were consumed."""

    def __init__(self, chunks: Iterator[bytes]) -> None:
        self.chunks = chunks
        self.consumed = 0

    def __iter__(self) -> Iterator[bytes]:
        for chunk in self.chunks:
            self.consumed += 1
            yield chunk


def test_decoded_body_at_limit_is_accepted() -> None:
    """A decoded body of exactly 16 MiB is accepted."""
    result = fetch_public_catalog(
        transport=_transport(lambda r: _raw_response(200, content=_padded(LIMIT)), [])
    )
    assert result.status == "updated"


def test_identity_body_one_byte_over_limit_is_rejected() -> None:
    """An identity body one byte over 16 MiB is rejected and last-good retained."""
    previous = _previous()
    result = fetch_public_catalog(
        previous,
        transport=_transport(
            lambda r: _raw_response(200, content=_padded(LIMIT + 1)), []
        ),
    )
    assert result == FetchResult("failed", previous.catalog, previous.etag)


def test_request_asks_for_identity_encoding() -> None:
    """Only uncompressed bodies are requested, so the size bound is on raw bytes."""
    seen: list[httpx.Request] = []
    fetch_public_catalog(
        transport=_transport(lambda r: _raw_response(200, content=BODY), seen)
    )
    assert seen[0].headers["accept-encoding"] == "identity"


def _gzip_bomb_single_chunk() -> Iterator[bytes]:
    """One compressed chunk that would expand far past the decoded bound."""
    import gzip

    yield gzip.compress(b" " * (LIMIT * 4))


def _gzip_no_output_chunks() -> Iterator[bytes]:
    """Compressed reads that produce no decompressed output (header then empty blocks)."""
    import gzip

    data = gzip.compress(b"")
    yield data[:10]
    for _ in range(1000):
        yield b"\x00\x00\x00\xff\xff"  # empty stored deflate blocks: no output


@pytest.mark.parametrize("encoding", ["gzip", "br", "deflate", "x-unknown"])
@pytest.mark.parametrize(
    "chunks",
    [_gzip_bomb_single_chunk, _gzip_no_output_chunks],
    ids=["expansion", "no_output"],
)
def test_non_identity_encoding_rejected_before_body_consumption(
    encoding: str,
    chunks: Callable[[], Iterator[bytes]],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A server ignoring identity is rejected without reading or decompressing the body."""
    stream = _CountingStream(chunks())
    previous = _previous()
    result = fetch_public_catalog(
        previous,
        transport=_transport(
            lambda r: httpx.Response(
                200, headers={"Content-Encoding": encoding}, stream=stream
            ),
            [],
        ),
    )
    assert result == FetchResult("failed", previous.catalog, previous.etag)
    assert stream.consumed == 0
    assert [r.levelname for r in _component(caplog)] == ["WARNING"]


def test_empty_raw_reads_still_hit_deadline() -> None:
    """Raw reads that yield no bytes are each checked against the total deadline."""
    stream = _CountingStream(iter([b""] * 10_000))
    result = fetch_public_catalog(
        _previous(),
        transport=_transport(lambda r: httpx.Response(200, stream=stream), []),
        clock=_FakeClock(step=1.0),
    )
    assert result.status == "failed"
    assert stream.consumed < 30


class _FakeClock:
    """A monotonic clock that advances a fixed step on every reading."""

    def __init__(self, step: float) -> None:
        self.now = 0.0
        self.step = step

    def __call__(self) -> float:
        self.now += self.step
        return self.now


def test_total_deadline_spans_body_consumption() -> None:
    """Many individually fast reads still fail once 15 seconds elapse in total."""
    chunks = [BODY[:1]] * 10_000
    stream = _CountingStream(iter(chunks))
    result = fetch_public_catalog(
        _previous(),
        transport=_transport(lambda r: httpx.Response(200, stream=stream), []),
        clock=_FakeClock(step=1.0),
    )
    assert result.status == "failed" and result.catalog == _previous().catalog
    assert stream.consumed < 30


def test_deadline_exceeded_during_decode_rejects_snapshot() -> None:
    """A body read in time is still rejected if decoding finishes past the deadline."""
    clock = _FakeClock(step=7.0)
    result = fetch_public_catalog(
        transport=_transport(lambda r: _raw_response(200, content=BODY), []),
        clock=clock,
    )
    assert result.status == "failed"


def test_fast_fetch_within_deadline_succeeds() -> None:
    """A fetch under the deadline is accepted with the injected clock."""
    result = fetch_public_catalog(
        transport=_transport(lambda r: _raw_response(200, content=BODY), []),
        clock=_FakeClock(step=0.001),
    )
    assert result.status == "updated"


class _JumpClock:
    """A clock that reads 0 until the transport is called, then jumps past the deadline."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


@pytest.mark.parametrize("status", [304, 200, 500])
def test_response_arriving_after_deadline_is_rejected(
    status: int, caplog: pytest.LogCaptureFixture
) -> None:
    """Deadline is checked once a response is acquired, before any status branch."""
    clock = _JumpClock()

    def slow(request: httpx.Request) -> httpx.Response:
        clock.now = 16.0
        return _raw_response(status, content=BODY if status == 200 else b"")

    previous = _previous()
    result = fetch_public_catalog(previous, transport=_transport(slow, []), clock=clock)
    assert result == FetchResult("failed", previous.catalog, previous.etag)
    assert "deadline exceeded" in caplog.text


@pytest.mark.parametrize(
    "previous", [None, _previous()], ids=["no_snapshot", "snapshot"]
)
def test_deeply_nested_json_is_a_safe_failure(
    previous: PreviousSnapshot | None,
) -> None:
    """Parser recursion exhaustion is a refresh failure that retains last-good data."""
    nested = b"[" * 200_000 + b"]" * 200_000
    result = fetch_public_catalog(
        previous,
        transport=_transport(lambda r: _raw_response(200, content=nested), []),
    )
    assert result.status == "failed"
    assert result.catalog == (previous.catalog if previous else None)


# --- Panel fix round 1: bounded printable-ASCII ETag policy and contained stream errors ---


def _raw_header_response(raw_etag: bytes) -> httpx.Response:
    """Return a 200 response whose ETag header carries the exact raw bytes."""
    return httpx.Response(
        200, headers=[(b"ETag", raw_etag)], stream=httpx.ByteStream(BODY)
    )


@pytest.mark.parametrize(
    "raw",
    [b'"\xe9t"', b'"a\x01b"', b'"a\tb"', b'"' + b"a" * 300 + b'"', b""],
    ids=["non_ascii", "control", "tab", "too_long", "empty"],
)
def test_invalid_response_etag_is_discarded_but_catalog_updates(raw: bytes) -> None:
    """An unusable response ETag never reaches the result; the valid catalog still updates."""
    seen: list[httpx.Request] = []
    result = fetch_public_catalog(
        transport=_transport(lambda r: _raw_header_response(raw), seen)
    )
    assert result.status == "updated"
    assert result.catalog == decode_catalog(json.loads(BODY))
    assert result.etag is None


@pytest.mark.parametrize(
    "etag", ['"ét"', '"a\nb"', '"a\x7fb"', '"' + "a" * 300 + '"', ""],
    ids=["non_ascii", "newline", "del", "too_long", "empty"],
)
def test_invalid_previous_etag_is_not_sent_and_fetch_still_works(etag: str) -> None:
    """Defense in depth: an unusable previous ETag is never sent as If-None-Match."""
    seen: list[httpx.Request] = []
    result = fetch_public_catalog(
        _previous(etag),
        transport=_transport(lambda r: _raw_response(200, content=BODY), seen),
    )
    assert "if-none-match" not in {k.lower() for k in seen[0].headers}
    assert result.status == "updated"


def test_non_ascii_etag_first_fetch_then_next_fetch_works() -> None:
    """Regression: a non-ASCII ETag can no longer break the following refresh."""
    seen: list[httpx.Request] = []
    first = fetch_public_catalog(
        transport=_transport(lambda r: _raw_header_response(b'"\xe9t"'), seen)
    )
    second = fetch_public_catalog(
        PreviousSnapshot(first.catalog, first.etag),
        transport=_transport(lambda r: httpx.Response(304), seen),
    )
    assert "if-none-match" not in {k.lower() for k in seen[1].headers}
    # Without a validator a 304 is still a retained previous snapshot, never a crash.
    assert second.catalog == first.catalog


def test_maximum_length_printable_etag_is_kept_and_sent() -> None:
    """A bounded printable-ASCII ETag (weak, with spaces) round-trips as a validator."""
    from models_dev_schema import MAX_ETAG_LENGTH

    etag = 'W/"' + "a b" * ((MAX_ETAG_LENGTH - 4) // 3) + '"'
    assert len(etag) <= MAX_ETAG_LENGTH
    seen: list[httpx.Request] = []
    result = fetch_public_catalog(
        transport=_transport(
            lambda r: _raw_response(200, content=BODY, headers={"ETag": etag}), seen
        )
    )
    assert result.etag == etag
    fetch_public_catalog(
        PreviousSnapshot(result.catalog, result.etag),
        transport=_transport(lambda r: httpx.Response(304), seen),
    )
    assert seen[1].headers["if-none-match"] == etag


def test_stream_error_is_contained_with_fixed_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A non-HTTPError httpx.StreamError keeps the previous snapshot and leaks nothing."""

    class _Exploding(httpx.SyncByteStream):
        def __iter__(self) -> Iterator[bytes]:
            raise httpx.StreamConsumed()  # a StreamError, not an HTTPError

    previous = _previous()
    with caplog.at_level("DEBUG", logger="models_dev_fetch"):
        result = fetch_public_catalog(
            previous,
            transport=httpx.MockTransport(
                lambda r: httpx.Response(200, stream=_Exploding())
            ),
        )
    assert result == FetchResult("failed", previous.catalog, previous.etag)
    messages = [r.getMessage() for r in _component(caplog)]
    assert messages == ["models.dev catalog refresh failed: transport error"]
