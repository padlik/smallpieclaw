"""Temporary-file tests for the independent versioned models.dev public cache."""

import json
import logging
from pathlib import Path

import pytest

from models_dev_cache import CachedSnapshot, ModelsDevCache
from models_dev_schema import decode_catalog

FIXTURES = Path(__file__).parent / "fixtures" / "models_dev"
PUBLIC = json.loads((FIXTURES / "public_snapshot_2026-12-01.json").read_text())
EDGES = json.loads((FIXTURES / "synthetic_edge_cases.json").read_text())


def _snapshot(document: dict = PUBLIC, etag: str | None = 'W/"abc"') -> CachedSnapshot:
    """Return a snapshot decoded from a fixture document."""
    return CachedSnapshot(
        decode_catalog(document), fetched_at=1_700_000_000.5, etag=etag
    )


def test_written_snapshot_loads_equal(tmp_path: Path) -> None:
    cache = ModelsDevCache(tmp_path / "models-dev-cache.json")
    snapshot = _snapshot()

    assert cache.write(snapshot) is True
    assert cache.load() == snapshot


def test_unknown_false_and_empty_values_survive_roundtrip(tmp_path: Path) -> None:
    from models_dev_schema import (
        PublicCatalog,
        PublicModelMetadata,
        PublicProvider,
        ReasoningControls,
        TokenBudget,
    )
    from types import MappingProxyType

    models = {
        "unknown": PublicModelMetadata(),
        "explicit": PublicModelMetadata(
            input_modalities=(),
            tool_calling=False,
            reasoning=False,
            temperature=False,
            reasoning_controls=ReasoningControls(),
        ),
        "rich": PublicModelMetadata(
            reasoning=True,
            reasoning_controls=ReasoningControls(
                True, ("low", "high"), (TokenBudget(-1, None), TokenBudget(0.5, 8))
            ),
        ),
    }
    catalog = PublicCatalog(
        MappingProxyType({"p": PublicProvider("p", MappingProxyType(models))})
    )
    cache = ModelsDevCache(tmp_path / "c.json")
    cache.write(CachedSnapshot(catalog, 1.0))

    loaded = cache.load()

    assert loaded is not None
    assert dict(loaded.catalog.providers["p"].models) == models


def test_arbitrarily_old_snapshot_still_loads(tmp_path: Path) -> None:
    cache = ModelsDevCache(tmp_path / "c.json")
    snapshot = CachedSnapshot(decode_catalog(EDGES), fetched_at=0.0, etag=None)
    cache.write(snapshot)

    assert cache.load() == snapshot


def test_missing_cache_is_absent_without_warning(tmp_path: Path, caplog) -> None:
    assert ModelsDevCache(tmp_path / "absent.json").load() is None
    assert caplog.records == []


def _valid_wire(tmp_path: Path) -> dict:
    """Return the parsed wire document of a valid written snapshot."""
    path = tmp_path / "wire.json"
    ModelsDevCache(path).write(_snapshot())
    return json.loads(path.read_text())


def _controls(effort_values: list | None = None, budgets: list | None = None) -> dict:
    """Return a wire reasoning-controls object."""
    return {
        "toggle": False,
        "effort_values": effort_values or [],
        "budgets": budgets or [],
    }


@pytest.mark.parametrize(
    "budgets",
    [
        [],
        [{"min": None, "max": None}],
        [{"min": -1, "max": 0}],
        [{"min": 0.5, "max": 10**30}],
        [{"min": 1, "max": 1}],
    ],
)
def test_valid_budget_shapes_still_load(tmp_path: Path, budgets: list) -> None:
    wire = _valid_wire(tmp_path)
    provider = next(iter(wire["providers"].values()))
    next(iter(provider["models"].values()))["reasoning_controls"] = _controls(
        ["low", "high"], budgets
    )
    path = tmp_path / "c.json"
    path.write_text(json.dumps(wire))

    assert ModelsDevCache(path).load() is not None


def _mutations() -> dict[str, object]:
    """Return named corruptions of a valid wire document (callables or raw bytes)."""

    def model(wire: dict) -> dict:
        provider = next(iter(wire["providers"].values()))
        return next(iter(provider["models"].values()))

    return {
        "not_json": b"{not json",
        "not_utf8": b"\xff\xfe",
        "nan": b'{"schema_version": NaN}',
        "future_version": lambda w: w.update(schema_version=2),
        "bool_version": lambda w: w.update(schema_version=True),
        "missing_version": lambda w: w.pop("schema_version"),
        "extra_top_key": lambda w: w.update(pricing={"x": 1}),
        "string_fetched_at": lambda w: w.update(fetched_at="yesterday"),
        "int_etag": lambda w: w.update(etag=5),
        "empty_providers": lambda w: w.update(providers={}),
        "string_context": lambda w: model(w).update(context_tokens="128000"),
        "bool_context": lambda w: model(w).update(context_tokens=True),
        "string_reasoning": lambda w: model(w).update(reasoning="yes"),
        "extra_model_key": lambda w: model(w).update(cost={"input": 1}),
        "missing_model_key": lambda w: model(w).pop("temperature"),
        "bad_modalities": lambda w: model(w).update(input_modalities=[""]),
        "bad_controls": lambda w: model(w).update(
            reasoning_controls={"toggle": 1, "effort_values": [], "budgets": []}
        ),
        "list_top": b"[]",
        "huge_fetched_at": lambda w: w.update(fetched_at=10**400),
        "budget_min_below_minus_one": lambda w: model(w).update(
            reasoning_controls=_controls(budgets=[{"min": -2, "max": None}])
        ),
        "budget_negative_max": lambda w: model(w).update(
            reasoning_controls=_controls(budgets=[{"min": None, "max": -1}])
        ),
        "budget_min_above_max": lambda w: model(w).update(
            reasoning_controls=_controls(budgets=[{"min": 9, "max": 3}])
        ),
        "duplicate_budgets": lambda w: model(w).update(
            reasoning_controls=_controls(budgets=[{"min": 1, "max": 2}] * 2)
        ),
        "effort_default": lambda w: model(w).update(
            reasoning_controls=_controls(effort_values=["default"])
        ),
        "effort_null": lambda w: model(w).update(
            reasoning_controls=_controls(effort_values=["null"])
        ),
        "duplicate_efforts": lambda w: model(w).update(
            reasoning_controls=_controls(effort_values=["low", "low"])
        ),
        "duplicate_key": b'{"schema_version": 1, "schema_version": 1}',
    }


@pytest.mark.parametrize("name", list(_mutations()))
def test_invalid_cache_is_absent_with_safe_warning(
    tmp_path: Path, caplog, name: str
) -> None:
    mutation = _mutations()[name]
    if isinstance(mutation, bytes):
        content = mutation
    else:
        wire = _valid_wire(tmp_path)
        mutation(wire)
        content = json.dumps(wire).encode()
    path = tmp_path / "c.json"
    path.write_bytes(content)

    with caplog.at_level(logging.WARNING):
        assert ModelsDevCache(path).load() is None

    assert path.read_bytes() == content
    assert [r.getMessage() for r in caplog.records] == [
        "models.dev cache ignored: invalid cache"
    ]


def test_unreadable_cache_is_absent_with_safe_warning(tmp_path: Path, caplog) -> None:
    path = tmp_path / "c.json"
    path.mkdir()

    with caplog.at_level(logging.WARNING):
        assert ModelsDevCache(path).load() is None

    assert [r.getMessage() for r in caplog.records] == [
        "models.dev cache ignored: unreadable cache"
    ]


def test_oversized_cache_is_absent_without_full_read(
    tmp_path: Path, caplog, monkeypatch
) -> None:
    import models_dev_cache

    monkeypatch.setattr(models_dev_cache, "MAX_CACHE_BYTES", 64)
    path = tmp_path / "c.json"
    path.write_bytes(b" " * 1000 + b"{}")
    original_open = Path.open
    reads: list[int] = []

    def spy_open(self: Path, *args, **kwargs):  # noqa: ANN202 - test spy
        stream = original_open(self, *args, **kwargs)
        original_read = stream.read

        def read(size: int = -1) -> bytes:
            reads.append(size)
            return original_read(size)

        stream.read = read
        return stream

    monkeypatch.setattr(Path, "open", spy_open)
    with caplog.at_level(logging.WARNING):
        assert ModelsDevCache(path).load() is None

    assert reads and all(0 <= size <= 65 for size in reads)
    assert [r.getMessage() for r in caplog.records] == [
        "models.dev cache ignored: oversized cache"
    ]


def test_cache_at_size_limit_loads(tmp_path: Path, monkeypatch) -> None:
    import models_dev_cache

    cache = ModelsDevCache(tmp_path / "c.json")
    cache.write(_snapshot())
    monkeypatch.setattr(models_dev_cache, "MAX_CACHE_BYTES", cache.path.stat().st_size)

    assert cache.load() == _snapshot()


def test_cache_bound_matches_network_bound() -> None:
    from models_dev_cache import MAX_CACHE_BYTES
    from models_dev_fetch import MAX_DECODED_BYTES

    assert MAX_CACHE_BYTES == MAX_DECODED_BYTES == 16 * 1024 * 1024


def test_failed_replace_preserves_prior_bytes(
    tmp_path: Path, caplog, monkeypatch
) -> None:
    import models_dev_cache

    cache = ModelsDevCache(tmp_path / "c.json")
    cache.write(_snapshot(EDGES))
    prior = cache.path.read_bytes()
    new = _snapshot()

    def fail_replace(*_args: object) -> None:
        raise OSError("disk full /secret/path")

    monkeypatch.setattr(models_dev_cache.os, "replace", fail_replace)
    with caplog.at_level(logging.WARNING):
        assert cache.write(new) is False

    assert cache.path.read_bytes() == prior
    assert sorted(p.name for p in tmp_path.iterdir()) == ["c.json"]
    assert [r.getMessage() for r in caplog.records] == ["models.dev cache write failed"]
    assert (
        new.catalog.providers
    )  # the caller's valid in-memory snapshot is untouched and usable


def test_unwritable_directory_write_reports_failure(tmp_path: Path, caplog) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("x")

    with caplog.at_level(logging.WARNING):
        assert ModelsDevCache(blocker / "c.json").write(_snapshot()) is False

    assert [r.getMessage() for r in caplog.records] == ["models.dev cache write failed"]


def test_serialization_drops_pricing_and_private_fields(tmp_path: Path) -> None:
    document = {
        "acme": {
            "id": "acme",
            "env": ["ACME_SECRET_KEY"],
            "npm": "@acme/sdk",
            "api": "https://api.acme.example/v1",
            "headers": {"Authorization": "Bearer sk-live-123"},
            "models": {
                "m": {
                    "tool_call": True,
                    "cost": {"input": 3.5, "output": 15},
                    "provider": {"body": {"secret": "sk-live-123"}},
                    "limit": {"context": 1000},
                }
            },
        }
    }
    path = tmp_path / "c.json"
    ModelsDevCache(path).write(_snapshot(document))

    text = path.read_text()

    for forbidden in (
        "ACME_SECRET_KEY",
        "sk-live-123",
        "cost",
        "3.5",
        "npm",
        "headers",
        "Authorization",
        "body",
    ):
        assert forbidden not in text
    assert "https://api.acme.example/v1" in text  # public endpoint association only


def test_write_accepts_only_public_snapshot_types() -> None:
    import inspect

    parameters = inspect.signature(ModelsDevCache.write).parameters
    assert list(parameters) == ["self", "snapshot"]
    assert set(CachedSnapshot.__dataclass_fields__) == {"catalog", "fetched_at", "etag"}


def test_inventory_and_selection_bytes_untouched(tmp_path: Path, monkeypatch) -> None:
    import xdg

    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    paths = xdg.xdg_paths("agent")
    inventory = paths.models_cache_file
    inventory.parent.mkdir(parents=True)
    inventory.write_bytes(b'{"schema_version":1,"providers":{}}\n')
    selection = tmp_path / "model.toml"
    selection.write_bytes(b'model = "conn/x"\n')
    cache = ModelsDevCache(paths.models_dev_cache_file)

    assert cache.write(_snapshot()) is True
    assert cache.load() == _snapshot()

    assert paths.models_dev_cache_file != inventory
    assert inventory.read_bytes() == b'{"schema_version":1,"providers":{}}\n'
    assert selection.read_bytes() == b'model = "conn/x"\n'


def test_unencodable_snapshot_write_fails_before_touching_files(
    tmp_path: Path, caplog
) -> None:
    cache = ModelsDevCache(tmp_path / "c.json")
    cache.write(_snapshot(EDGES))
    prior = cache.path.read_bytes()
    lone_surrogate = json.loads('{"p": {"models": {"\\ud800": {"tool_call": true}}}}')
    new = _snapshot(lone_surrogate)

    with caplog.at_level(logging.WARNING):
        assert cache.write(new) is False

    assert cache.path.read_bytes() == prior
    assert sorted(p.name for p in tmp_path.iterdir()) == ["c.json"]
    assert [r.getMessage() for r in caplog.records] == ["models.dev cache write failed"]
    assert "\ud800" in new.catalog.providers["p"].models


def test_snapshot_violating_cache_contract_is_not_written(
    tmp_path: Path, caplog
) -> None:
    from types import MappingProxyType

    from models_dev_schema import (
        PublicCatalog,
        PublicModelMetadata,
        PublicProvider,
        ReasoningControls,
        TokenBudget,
    )

    bad = PublicModelMetadata(
        reasoning_controls=ReasoningControls(budgets=(TokenBudget(9, 3),))
    )
    catalog = PublicCatalog(
        MappingProxyType({"p": PublicProvider("p", MappingProxyType({"m": bad}))})
    )
    cache = ModelsDevCache(tmp_path / "c.json")

    with caplog.at_level(logging.WARNING):
        assert cache.write(CachedSnapshot(catalog, 1.0)) is False

    assert list(tmp_path.iterdir()) == []
    assert [r.getMessage() for r in caplog.records] == ["models.dev cache write failed"]


def test_oversized_serialized_snapshot_is_not_written(
    tmp_path: Path, caplog, monkeypatch
) -> None:
    import models_dev_cache

    cache = ModelsDevCache(tmp_path / "c.json")
    cache.write(_snapshot(EDGES))
    prior = cache.path.read_bytes()
    monkeypatch.setattr(models_dev_cache, "MAX_CACHE_BYTES", len(prior) + 10)

    with caplog.at_level(logging.WARNING):
        assert cache.write(_snapshot()) is False

    assert cache.path.read_bytes() == prior
    assert sorted(p.name for p in tmp_path.iterdir()) == ["c.json"]
    assert [r.getMessage() for r in caplog.records] == ["models.dev cache write failed"]


def test_serialized_snapshot_at_size_limit_is_written(
    tmp_path: Path, monkeypatch
) -> None:
    import models_dev_cache

    probe = ModelsDevCache(tmp_path / "probe.json")
    probe.write(_snapshot())
    monkeypatch.setattr(models_dev_cache, "MAX_CACHE_BYTES", probe.path.stat().st_size)

    assert ModelsDevCache(tmp_path / "c.json").write(_snapshot()) is True


@pytest.mark.parametrize(
    "etag", ['"ét"', '"a\x01b"', '"' + "a" * 300 + '"', ""],
    ids=["non_ascii", "control", "too_long", "empty"],
)
def test_cached_invalid_etag_is_discarded_but_snapshot_kept(tmp_path: Path, etag: str) -> None:
    """Panel fix: an unusable cached ETag is dropped; the good catalog still loads."""
    cache = ModelsDevCache(tmp_path / "cache.json")
    catalog = decode_catalog(json.loads((FIXTURES / "public_snapshot_2026-12-01.json").read_text()))
    assert cache.write(CachedSnapshot(catalog, 5.0, '"ok"'))
    wire = json.loads(cache.path.read_text(encoding="utf-8"))
    wire["etag"] = etag
    cache.path.write_text(json.dumps(wire, ensure_ascii=False), encoding="utf-8")
    loaded = cache.load()
    assert loaded is not None
    assert loaded.catalog == catalog and loaded.fetched_at == 5.0
    assert loaded.etag is None
