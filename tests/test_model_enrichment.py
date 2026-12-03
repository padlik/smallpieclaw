"""Task 2.4: immutable effective metadata merged from provider facts and models.dev.

Covers the pure merge (unknown-only fill, explicit false precedence, image
vision fill, reasoning=false control suppression) and the registry view and
admission paths (four adapters, exact provider/model joins, uncached explicit
targets, removed entries, stable pins) without touching provider records, the
inventory cache or the public cache.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType

import pytest

from model_registry import (
    CatalogDocument,
    ModelMetadata,
    ModelRecord,
    ModelRegistry,
    ProviderState,
    effective_metadata,
)
from models_dev_cache import CachedSnapshot, ModelsDevCache
from models_dev_catalog import ModelsDevCatalog
from models_dev_fetch import FetchResult, PreviousSnapshot
from models_dev_schema import (
    PublicCatalog,
    PublicModelMetadata,
    PublicProvider,
    ReasoningControls,
)
from tests.model_stores import ModelStores

CONTROLS = ReasoningControls(toggle=True, effort_values=("low", "high"))
RICH = PublicModelMetadata(
    context_tokens=200_000,
    input_tokens=180_000,
    output_tokens=32_000,
    input_modalities=("text", "image"),
    output_modalities=("text",),
    tool_calling=True,
    reasoning=True,
    temperature=False,
    reasoning_controls=CONTROLS,
)


# ---------------------------------------------------------------------------
# Pure merge
# ---------------------------------------------------------------------------


def test_unknown_provider_fields_are_filled_from_public() -> None:
    """Every unknown provider field takes the corresponding public value."""
    merged = effective_metadata(ModelMetadata(), RICH)
    assert merged == ModelMetadata(
        context_tokens=200_000,
        input_tokens=180_000,
        output_tokens=32_000,
        vision=True,
        tool_calling=True,
        reasoning=True,
        input_modalities=("text", "image"),
        output_modalities=("text",),
        temperature=False,
        reasoning_controls=CONTROLS,
    )


def test_known_provider_values_including_false_win() -> None:
    """Known provider facts (including explicit false) are never overwritten."""
    provider = ModelMetadata(8_192, 4_096, 1_024, False, False, True)
    merged = effective_metadata(provider, RICH)
    assert (merged.context_tokens, merged.input_tokens, merged.output_tokens) == (8_192, 4_096, 1_024)
    assert (merged.vision, merged.tool_calling, merged.reasoning) == (False, False, True)
    assert merged.reasoning_controls == CONTROLS


def test_no_public_entry_returns_provider_metadata_unchanged() -> None:
    """Without a matched public entry the provider metadata is returned as is."""
    provider = ModelMetadata(context_tokens=1_000, vision=None)
    assert effective_metadata(provider, None) is provider


@pytest.mark.parametrize(
    ("modalities", "expected"),
    [(("text", "image"), True), (("text",), False), (None, None)],
    ids=["image-listed", "image-absent", "modalities-unknown"],
)
def test_unknown_vision_fills_only_from_public_input_image_membership(
    modalities: tuple[str, ...] | None, expected: bool | None
) -> None:
    """Unknown vision derives from public input modality image membership only."""
    public = PublicModelMetadata(input_modalities=modalities, output_modalities=("image",))
    assert effective_metadata(ModelMetadata(), public).vision is expected


def test_known_text_only_provider_modalities_keep_unknown_vision_false() -> None:
    """A known provider text-only list wins; vision derives from it, not from public image."""
    provider = ModelMetadata(input_modalities=("text",))
    merged = effective_metadata(provider, PublicModelMetadata(input_modalities=("text", "image")))
    assert merged.input_modalities == ("text",)
    assert merged.vision is False


def test_known_image_provider_modalities_keep_unknown_vision_true() -> None:
    """A known provider image list wins over a public text-only list for derived vision."""
    provider = ModelMetadata(input_modalities=("text", "image"))
    merged = effective_metadata(provider, PublicModelMetadata(input_modalities=("text",)))
    assert merged.input_modalities == ("text", "image")
    assert merged.vision is True


@pytest.mark.parametrize("vision", [True, False])
def test_known_provider_vision_wins_over_any_modalities(vision: bool) -> None:
    """Explicit provider vision is never replaced by a modality-derived value."""
    public = PublicModelMetadata(input_modalities=("text",) if vision else ("text", "image"))
    assert effective_metadata(ModelMetadata(vision=vision), public).vision is vision


def test_limits_are_not_inferred_from_each_other() -> None:
    """A public context limit never produces an input or output limit."""
    merged = effective_metadata(ModelMetadata(), PublicModelMetadata(context_tokens=100))
    assert (merged.context_tokens, merged.input_tokens, merged.output_tokens) == (100, None, None)


def test_provider_reasoning_false_suppresses_public_controls() -> None:
    """Provider reasoning=false wins and leaves no effective controls."""
    merged = effective_metadata(ModelMetadata(reasoning=False), RICH)
    assert merged.reasoning is False
    assert merged.reasoning_controls == ReasoningControls()


def test_merge_does_not_mutate_inputs() -> None:
    """Both source objects stay equal to their originals."""
    provider = ModelMetadata(context_tokens=5)
    effective_metadata(provider, RICH)
    assert provider == ModelMetadata(context_tokens=5)
    assert RICH.context_tokens == 200_000


# ---------------------------------------------------------------------------
# Registry view and admission
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Conn:
    """Minimal configured connection with the optional catalog override."""

    name: str
    type: str
    api_key: str = field(repr=False, default="env:K")
    base_url: str | None = field(repr=False, default=None)
    request_timeout: int = 20
    models_dev_provider: str | None = None


@dataclass(frozen=True)
class Resolved:
    """Resolved connection echoing the configured identity."""

    provider_id: str
    adapter: str
    base_url: str | None = field(repr=False)
    request_timeout: int = 20
    api_key: str = field(repr=False, default="secret")


@dataclass(frozen=True)
class Inventory:
    """Discovery result for one connection."""

    provider_id: str
    adapter: str
    models: tuple[ModelRecord, ...]
    last_success_at: str = "2026-12-01T00:00:00Z"


class Discovery:
    """Discovery boundary returning a scripted inventory per connection."""

    def __init__(self) -> None:
        """Start with no scripted responses."""
        self.responses: dict[str, Inventory] = {}

    def fetch(self, connection: Resolved) -> Inventory:
        """Return the scripted inventory for ``connection``."""
        return self.responses[connection.provider_id]


def resolve(config: Conn) -> Resolved:
    """Resolve a configured connection without any secret lookup."""
    return Resolved(config.name, config.type, config.base_url)


def _catalog(providers: dict[str, dict[str, PublicModelMetadata]], api: dict[str, str] | None = None) -> PublicCatalog:
    """Build an immutable public catalog."""
    api = api or {}
    return PublicCatalog(
        MappingProxyType(
            {
                key: PublicProvider(key, MappingProxyType(models), api.get(key))
                for key, models in providers.items()
            }
        )
    )


def _public(tmp_path: Path, catalog: PublicCatalog) -> ModelsDevCatalog:
    """A real public service loaded from a seeded public cache (no network)."""
    cache = ModelsDevCache(tmp_path / "models-dev.json")
    assert cache.write(CachedSnapshot(catalog, 1.0, None))
    return ModelsDevCatalog(cache, fetch=lambda previous: FetchResult("failed", None, None))


def _build(
    tmp_path: Path,
    connections: tuple[Conn, ...],
    cached: tuple[ModelRecord, ...],
    catalog: PublicCatalog,
    discovery: Discovery | None = None,
) -> tuple[ModelRegistry, ModelStores, ModelsDevCatalog]:
    """Seed the inventory cache and build a registry over a seeded public service."""
    stores = ModelStores.at(tmp_path)
    if cached:
        stores.seed(
            CatalogDocument(
                1,
                1,
                tuple(ProviderState(c.name, c.type, "2026-11-01T00:00:00Z", "fresh") for c in connections),
                cached,
            )
        )
    public = _public(tmp_path, catalog)
    registry = stores.registry(
        {c.name: c for c in connections}, discovery or Discovery(), resolve, public_catalog=public
    )
    return registry, stores, public


def _record(connection: str, upstream: str, metadata: ModelMetadata | None = None) -> ModelRecord:
    """A provider-reported inventory record."""
    return ModelRecord(f"{connection}/{upstream}", connection, upstream, upstream, metadata or ModelMetadata())


@pytest.mark.parametrize(
    ("adapter", "catalog_id"),
    [("openai", "openai"), ("anthropic", "anthropic"), ("google", "google"), ("ollama", "ollama-cloud")],
)
def test_all_four_adapters_enrich_view_and_pin_by_official_endpoint(
    tmp_path: Path, adapter: str, catalog_id: str
) -> None:
    """Each adapter's default official endpoint joins its exact catalog provider/model."""
    record = _record("c", "m", ModelMetadata(context_tokens=10))
    registry, _, _ = _build(
        tmp_path, (Conn("c", adapter),), (record,), _catalog({catalog_id: {"m": RICH}})
    )
    view_record = registry.view().models[0]
    assert view_record.metadata.context_tokens == 10  # provider fact wins
    assert view_record.metadata.output_tokens == 32_000
    assert view_record.metadata.reasoning_controls == CONTROLS
    pin = registry.admit("c/m")
    assert pin.model.metadata == view_record.metadata


def test_join_is_exact_and_never_cross_provider_or_suffix_stripped(tmp_path: Path) -> None:
    """Only the resolved provider's exact model key matches."""
    cached = (_record("c", "m"), _record("c", "m:latest"), _record("c", "other"))
    catalog = _catalog({"openai": {"m": RICH}, "anthropic": {"other": RICH}})
    registry, _, _ = _build(tmp_path, (Conn("c", "openai"),), cached, catalog)
    by_id = {r.id: r.metadata for r in registry.view().models}
    assert by_id["c/m"].context_tokens == 200_000
    assert by_id["c/m:latest"] == ModelMetadata()
    assert by_id["c/other"] == ModelMetadata()


def test_unresolved_endpoint_leaves_metadata_unknown_and_override_resolves(tmp_path: Path) -> None:
    """A private endpoint stays unknown; an explicit override joins exactly."""
    catalog = _catalog({"acme": {"m": RICH}})
    connections = (
        Conn("a", "openai", base_url="https://private.example/v1"),
        Conn("b", "openai", base_url="https://private.example/v1", models_dev_provider="acme"),
    )
    registry, _, _ = _build(tmp_path, connections, (_record("a", "m"), _record("b", "m")), catalog)
    by_id = {r.id: r.metadata for r in registry.view().models}
    assert by_id["a/m"] == ModelMetadata()
    assert by_id["b/m"].context_tokens == 200_000


def test_uncached_explicit_target_enriched_by_exact_match_only(tmp_path: Path) -> None:
    """An uncached explicit selector is enriched when exact, unknown otherwise; no candidate added."""
    registry, _, _ = _build(
        tmp_path, (Conn("c", "openai"),), (), _catalog({"openai": {"m": RICH, "extra": RICH}})
    )
    assert registry.view().models == ()
    assert registry.admit("c/m").model.metadata.context_tokens == 200_000
    assert registry.admit("c/M").model.metadata == ModelMetadata()
    assert registry.view().models == ()


def test_sources_and_persisted_caches_are_not_polluted(tmp_path: Path) -> None:
    """Provider records, the inventory cache bytes and the public cache bytes stay unchanged."""
    record = _record("c", "m", ModelMetadata(context_tokens=10))
    registry, stores, _ = _build(tmp_path, (Conn("c", "openai"),), (record,), _catalog({"openai": {"m": RICH}}))
    before_inventory = stores.snapshot()
    before_public = (tmp_path / "models-dev.json").read_bytes()
    registry.view()
    registry.admit("c/m")
    assert registry._document.models == (record,)
    assert registry._models["c/m"] == record
    assert stores.snapshot() == before_inventory
    assert (tmp_path / "models-dev.json").read_bytes() == before_public
    persisted = json.loads(stores.cache.path.read_text())
    assert "reasoning_controls" not in json.dumps(persisted)


def test_refresh_persists_six_provider_fields_only(tmp_path: Path) -> None:
    """A provider refresh writes provider facts only, never merged public fields."""
    discovery = Discovery()
    discovery.responses["c"] = Inventory("c", "openai", (_record("c", "m"),))
    registry, stores, _ = _build(tmp_path, (Conn("c", "openai"),), (), _catalog({"openai": {"m": RICH}}), discovery)
    registry.refresh()
    text = stores.cache.path.read_text()
    assert "200000" not in text and "modalities" not in text
    assert registry.view().models[0].metadata.context_tokens == 200_000


def test_removed_public_entry_unenriches_view_but_keeps_issued_pin(tmp_path: Path) -> None:
    """A later successful catalog that drops the model leaves old pins enriched."""
    record = _record("c", "m")
    cache = ModelsDevCache(tmp_path / "models-dev.json")
    assert cache.write(CachedSnapshot(_catalog({"openai": {"m": RICH}}), 1.0, None))

    def fetch(previous: PreviousSnapshot | None) -> FetchResult:
        """Return a valid catalog that no longer lists the model."""
        return FetchResult("updated", _catalog({"openai": {"x": RICH}}), None)

    public = ModelsDevCatalog(cache, fetch=fetch)
    stores = ModelStores.at(tmp_path)
    stores.seed(CatalogDocument(1, 1, (ProviderState("c", "openai", "2026-11-01T00:00:00Z", "fresh"),), (record,)))
    registry = stores.registry({"c": Conn("c", "openai")}, Discovery(), resolve, public_catalog=public)
    registry.select("c/m")
    pin = registry.admit()
    public.refresh()
    assert pin.model.metadata.context_tokens == 200_000
    assert registry.view().models[0].metadata == ModelMetadata()
    assert registry.admit().model.metadata == ModelMetadata()
    assert registry.view(pin).pinned_model is pin.model


def test_no_public_service_keeps_provider_records_identical(tmp_path: Path) -> None:
    """Without a public service the view and pin carry the provider record itself."""
    record = _record("c", "m", ModelMetadata(context_tokens=10))
    stores = ModelStores.at(tmp_path)
    stores.seed(CatalogDocument(1, 1, (ProviderState("c", "openai", "2026-11-01T00:00:00Z", "fresh"),), (record,)))
    registry = stores.registry({"c": Conn("c", "openai")}, Discovery(), resolve)
    source = registry._models["c/m"]
    assert source == record
    assert registry.view().models[0] is source
    assert registry.admit("c/m").model is source
