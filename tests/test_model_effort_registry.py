"""Task 3.2: registry effort selection, effective resolution and immutable pins.

Real registry, real effort/selection/cache files and a seeded public catalog;
only credential resolution is a local fake (system boundary).
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType

import pytest

from model_effort import ModelEffortStore, NamedEffort, ToggleEffort
from model_registry import (
    ModelMetadata,
    ModelRegistry,
    ModelRegistryError,
    effort_choices,
)
from models_dev_cache import CachedSnapshot, ModelsDevCache
from models_dev_catalog import ModelsDevCatalog
from models_dev_fetch import FetchResult
from models_dev_schema import PublicCatalog, PublicModelMetadata, PublicProvider, ReasoningControls
from tests.model_stores import ModelStores

BOTH = ReasoningControls(toggle=True, effort_values=("low", "high"))


@dataclass(frozen=True)
class Conn:
    """Minimal configured connection."""

    name: str
    type: str
    base_url: str | None = None
    api_key: str = field(default="", repr=False)
    request_timeout: float = 30.0


@dataclass(frozen=True)
class Resolved:
    """Resolved connection snapshot."""

    provider_id: str
    adapter: str
    base_url: str | None
    request_timeout: float = 30.0


class Discovery:
    """Discovery is never contacted by these tests."""

    def discover(self, connection: object) -> object:  # pragma: no cover - guard
        raise AssertionError("no discovery expected")


def resolve(config: Conn) -> Resolved:
    """Resolve credentials (fake boundary)."""
    return Resolved(config.name, config.type, config.base_url)


_CATALOG_KEY = {"openai": "openai", "anthropic": "anthropic", "google": "google", "ollama": "ollama-cloud"}
_OLLAMA_CLOUD = "https://ollama.com"


def _build(
    tmp_path: Path,
    adapter: str = "openai",
    controls: ReasoningControls | None = BOTH,
    reasoning: bool | None = True,
    *,
    with_store: bool = True,
) -> tuple[ModelRegistry, ModelEffortStore]:
    """Registry over connection ``c`` with public model ``m`` advertising ``controls``."""
    meta = PublicModelMetadata(reasoning=reasoning, reasoning_controls=controls)
    key = _CATALOG_KEY[adapter]
    catalog = PublicCatalog(
        MappingProxyType({key: PublicProvider(key, MappingProxyType({"m": meta}), None)})
    )
    cache = ModelsDevCache(tmp_path / "models-dev.json")
    assert cache.write(CachedSnapshot(catalog, 1.0, None))
    public = ModelsDevCatalog(cache, fetch=lambda previous: FetchResult("failed", None, None))
    base = _OLLAMA_CLOUD if adapter == "ollama" else None
    store = ModelEffortStore(tmp_path / "model-effort.toml")
    kwargs = {"effort_store": store} if with_store else {}
    registry = ModelStores.at(tmp_path).registry(
        {"c": Conn("c", adapter, base)}, Discovery(), resolve, public_catalog=public, **kwargs
    )
    return registry, store


# --- rendered choice map ----------------------------------------------------


def test_choice_map_per_adapter_and_escaping() -> None:
    """Default reserved; named exact (prefix-escaped); toggles only for Ollama."""
    controls = ReasoningControls(toggle=True, effort_values=("high", "toggle:on", "level:x", "none"))
    meta = ModelMetadata(reasoning=True, reasoning_controls=controls)
    assert dict(effort_choices("openai", meta)) == {
        "default": None,
        "high": NamedEffort("high"),
        "level:toggle:on": NamedEffort("toggle:on"),
        "level:level:x": NamedEffort("level:x"),
        "none": NamedEffort("none"),
    }
    ollama = dict(effort_choices("ollama", meta))
    assert ollama["toggle:on"] == ToggleEffort(True)
    assert ollama["toggle:off"] == ToggleEffort(False)
    assert ollama["level:toggle:on"] == NamedEffort("toggle:on")
    for adapter in ("google", "anthropic"):
        assert dict(effort_choices(adapter, meta)) == {"default": None}


def test_choice_map_suppressed_or_unknown_is_default_only() -> None:
    """Reasoning=false, unknown or budget-only controls offer only default."""
    assert dict(effort_choices("openai", ModelMetadata(reasoning=False, reasoning_controls=BOTH))) == {
        "default": None
    }
    assert dict(effort_choices("ollama", ModelMetadata())) == {"default": None}
    assert dict(effort_choices("openai", ModelMetadata(reasoning_controls=ReasoningControls()))) == {
        "default": None
    }


# --- save / state -----------------------------------------------------------


def test_save_named_persists_and_pins_without_selection_revision(tmp_path: Path) -> None:
    """A valid save persists before success and does not bump selection revision."""
    registry, store = _build(tmp_path)
    registry.select("c/m")
    before = registry.view().selection_revision
    result = registry.set_effort("c/m", "high", expected_selection_revision=before)
    assert result.status == "saved"
    assert ModelEffortStore(store.path).load().status == "valid"
    assert registry.view().selection_revision == before
    state = registry.effort_state("c/m")
    assert state.saved == NamedEffort("high")
    assert state.effective == NamedEffort("high")
    assert registry.admit("c/m").effort == NamedEffort("high")


def test_unadvertised_choice_rejected_without_write(tmp_path: Path) -> None:
    """Exact lookup only: unknown, guessed or prefix-stripped choices fail."""
    registry, store = _build(tmp_path)
    for key in ("medium", "level:high", "toggle:on", "High"):
        with pytest.raises(ModelRegistryError) as caught:
            registry.set_effort("c/m", key)
        assert caught.value.code == "unsupported_effort"
    assert not store.path.exists()


def test_ollama_toggle_off_distinct_from_named(tmp_path: Path) -> None:
    """Official-cloud Ollama accepts the advertised toggle as a typed bool."""
    registry, _ = _build(tmp_path, "ollama")
    registry.set_effort("c/m", "toggle:off")
    assert registry.admit("c/m").effort == ToggleEffort(False)


@pytest.mark.parametrize("adapter", ["google", "anthropic"])
def test_default_only_adapters_reject_named(tmp_path: Path, adapter: str) -> None:
    """Adapters without encoders only offer default."""
    registry, _ = _build(tmp_path, adapter)
    with pytest.raises(ModelRegistryError):
        registry.set_effort("c/m", "high")
    assert registry.set_effort("c/m", "default").status == "saved"


def test_default_always_clears(tmp_path: Path) -> None:
    """Default deletes the saved key even when the saved value is obsolete."""
    registry, store = _build(tmp_path)
    store.set("c/m", NamedEffort("obsolete"))
    registry.set_effort("c/m", "default")
    assert ModelEffortStore(store.path).get("c/m") is None
    assert registry.admit("c/m").effort is None


def test_removed_choice_stays_saved_but_effective_default(tmp_path: Path) -> None:
    """An obsolete saved value is kept verbatim but pins default; nothing is rewritten."""
    registry, store = _build(tmp_path)
    store.set("c/m", NamedEffort("ultra"))
    raw = store.path.read_bytes()
    state = registry.effort_state("c/m")
    assert (state.saved, state.effective) == (NamedEffort("ultra"), None)
    assert registry.admit("c/m").effort is None
    assert store.path.read_bytes() == raw


def test_saved_toggle_on_openai_is_effective_default(tmp_path: Path) -> None:
    """A typed toggle on an adapter without toggle encoding is unmatched."""
    registry, store = _build(tmp_path)
    store.set("c/m", ToggleEffort(True))
    assert registry.admit("c/m").effort is None


def test_stale_selection_revision_rejected(tmp_path: Path) -> None:
    """Callback revalidation: a changed model selection revision refuses the save."""
    registry, store = _build(tmp_path)
    stale = registry.view().selection_revision
    registry.select("c/m")
    with pytest.raises(ModelRegistryError) as caught:
        registry.set_effort("c/m", "high", expected_selection_revision=stale)
    assert caught.value.code == "selection_changed"
    assert not store.path.exists()


def test_persistence_failure_publishes_nothing(tmp_path: Path) -> None:
    """A failed write leaves memory and pins unchanged."""
    registry, store = _build(tmp_path)
    store.path.mkdir()  # replace target is a directory -> write fails
    with pytest.raises(ModelRegistryError) as caught:
        registry.set_effort("c/m", "high")
    assert caught.value.code == "persistence_failed"
    assert registry.admit("c/m").effort is None


def test_corrupt_effort_recovered_deliberately_without_touching_selection(tmp_path: Path) -> None:
    """Corrupt effort file: default effective; a deliberate save recovers only it."""
    (tmp_path / "model-effort.toml").write_text("garbage = [", encoding="utf-8")
    selection = tmp_path / "models-selection.toml"
    selection.write_text("not toml [", encoding="utf-8")
    registry, _ = _build(tmp_path)
    assert registry.admit("c/m").effort is None
    assert registry.set_effort("c/m", "low").status == "recovered"
    assert selection.read_text(encoding="utf-8") == "not toml ["


def test_no_store_is_backward_compatible(tmp_path: Path) -> None:
    """Without an injected store pins are default and saves are refused."""
    registry, _ = _build(tmp_path, with_store=False)
    assert registry.admit("c/m").effort is None
    with pytest.raises(ModelRegistryError):
        registry.set_effort("c/m", "high")


# --- admission snapshot ----------------------------------------------------


def test_pin_is_snapshotted_before_credential_resolution(tmp_path: Path) -> None:
    """Changes made while credentials resolve do not alter the issued pin."""
    registry, store = _build(tmp_path)
    registry.set_effort("c/m", "low")
    entered, release = threading.Event(), threading.Event()

    def slow(config: Conn) -> Resolved:
        entered.set()
        assert release.wait(5)
        return resolve(config)

    registry._credential_resolver = slow  # inject the boundary for this run
    result: list[object] = []
    worker = threading.Thread(target=lambda: result.append(registry.admit("c/m")))
    worker.start()
    assert entered.wait(5)
    registry.set_effort("c/m", "high")  # lock released during resolution
    release.set()
    worker.join(5)
    assert result[0].effort == NamedEffort("low")
    registry._credential_resolver = resolve
    assert registry.admit("c/m").effort == NamedEffort("high")


def test_scheduled_admission_uses_saved_intent(tmp_path: Path) -> None:
    """Scheduled admission reads the same target-pair intent."""
    registry, _ = _build(tmp_path)
    registry.select("c/m")
    registry.set_effort("c/m", "high")
    assert registry.admit_scheduled().effort == NamedEffort("high")
    assert registry.admit().effort == NamedEffort("high")


def test_concurrent_saves_serialize_last_write_wins(tmp_path: Path) -> None:
    """Concurrent valid saves all succeed; durable and memory states agree."""
    registry, store = _build(tmp_path)
    threads = [
        threading.Thread(target=registry.set_effort, args=("c/m", key)) for key in ("low", "high") * 5
    ]
    for item in threads:
        item.start()
    for item in threads:
        item.join(5)
    on_disk = ModelEffortStore(store.path)
    on_disk.load()
    assert on_disk.get("c/m") == registry.effort_state("c/m").saved


# --- provider context threading ---------------------------------------------


def test_provider_context_carries_pinned_effort_and_defaults_to_none() -> None:
    """The adapter context receives exactly the pinned effort; default pins carry None."""
    from dataclasses import replace

    import httpx

    from tests.run_model_fixtures import make_run_model_client

    client = make_run_model_client(
        "openai", httpx.MockTransport(lambda request: httpx.Response(200, json={})), metadata=ModelMetadata()
    )
    assert client._provider_context("json").effort is None
    client._run_model = replace(client._run_model, effort=NamedEffort("high"))
    assert client._provider_context("json").effort == NamedEffort("high")


def test_graph_extraction_context_never_carries_effort() -> None:
    """Auxiliary graph extraction stays default even from an effort-bearing pin."""
    from dataclasses import replace

    import httpx

    from config_schema import AgentConfig
    from llm_client import LLMClient
    from tests.run_model_fixtures import make_run_model_client

    base = make_run_model_client(
        "openai", httpx.MockTransport(lambda request: httpx.Response(200, json={})), metadata=ModelMetadata()
    )
    pin = replace(base._run_model, effort=NamedEffort("high"))
    graph = LLMClient.for_graph_extraction(
        pin,
        agent_config=AgentConfig(ctx_max_tokens=4096),
        http_transport=httpx.MockTransport(lambda request: httpx.Response(200, json={})),
    )
    assert graph._provider_context("json").effort is None


@pytest.mark.parametrize("active", ["c/other", None], ids=["other-active", "no-active"])
def test_bound_save_requires_current_active_target(tmp_path: Path, active: str | None) -> None:
    """A bound (callback) save fails unless the selector is the current active Main."""
    registry, store = _build(tmp_path)
    if active is not None:
        registry.select(active)
    revision = registry.view().selection_revision
    with pytest.raises(ModelRegistryError) as caught:
        registry.set_effort("c/m", "high", expected_selection_revision=revision)
    assert caught.value.code == "selection_changed"
    assert not store.path.exists()
    assert registry.effort_state("c/m").saved is None
    assert registry.view().selection_revision == revision


def test_effort_choice_key_is_public_and_shared_by_formatter() -> None:
    """Panel fix NIT5: the rendered-key rule is a public name the formatter reuses (no copy)."""
    import model_registry
    import telegram_formatter

    assert telegram_formatter.effort_choice_key is model_registry.effort_choice_key
    assert model_registry.effort_choice_key("toggle:on") == "level:toggle:on"
    assert model_registry.effort_choice_key("level:x") == "level:level:x"
    assert model_registry.effort_choice_key("high") == "high"
    assert not hasattr(model_registry, "_choice_key")
