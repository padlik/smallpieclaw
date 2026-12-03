"""Task 5.1: the ``/effort`` Telegram command (bare display and typed choice).

A real ``ModelRegistry`` with real effort/selection/cache files and a seeded
public models.dev snapshot; only credential resolution and the Telegram
transport (update/message objects) are local fakes at system boundaries.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Any
from unittest.mock import MagicMock

from model_effort import ModelEffortStore, NamedEffort, ToggleEffort
from model_registry import ModelRegistry
from models_dev_cache import CachedSnapshot, ModelsDevCache
from models_dev_catalog import ModelsDevCatalog
from models_dev_fetch import FetchResult
from models_dev_schema import PublicCatalog, PublicModelMetadata, PublicProvider, ReasoningControls
from telegram_commands import cmd_effort
from tests.model_stores import ModelStores

NO_MODEL = "❌ No model is selected. Use /models to select a model, then send /effort again."
_CATALOG_KEY = {"openai": "openai", "anthropic": "anthropic", "google": "google", "ollama": "ollama-cloud"}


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
    """Discovery must never be contacted by ``/effort`` (no hidden refresh)."""

    def discover(self, connection: object) -> object:  # pragma: no cover - guard
        """Fail loudly if any refresh is attempted."""
        raise AssertionError("no discovery expected")


def _resolve(config: Conn) -> Resolved:
    """Resolve credentials (fake system boundary)."""
    return Resolved(config.name, config.type, config.base_url)


def _build(
    tmp_path: Path,
    adapter: str = "ollama",
    controls: ReasoningControls | None = ReasoningControls(toggle=True, effort_values=("low", "high")),
    *,
    snapshot: bool = True,
    model: str = "m",
) -> tuple[ModelRegistry, ModelEffortStore]:
    """Real registry over connection ``c`` whose public model ``model`` advertises ``controls``."""
    public = None
    if snapshot:
        meta = PublicModelMetadata(reasoning=True, reasoning_controls=controls)
        key = _CATALOG_KEY[adapter]
        catalog = PublicCatalog(
            MappingProxyType({key: PublicProvider(key, MappingProxyType({model: meta}), None)})
        )
        cache = ModelsDevCache(tmp_path / "models-dev.json")
        assert cache.write(CachedSnapshot(catalog, 1.0, None))
        public = ModelsDevCatalog(cache, fetch=lambda previous: FetchResult("failed", None, None))
    base = "https://ollama.com" if adapter == "ollama" else None
    store = ModelEffortStore(tmp_path / "model-effort.toml")
    kwargs: dict[str, Any] = {"effort_store": store}
    if public is not None:
        kwargs["public_catalog"] = public
    registry = ModelStores.at(tmp_path).registry(
        {"c": Conn("c", adapter, base)}, Discovery(), _resolve, **kwargs
    )
    return registry, store


def _iface(registry: ModelRegistry, allowed: int = 42) -> MagicMock:
    """Fake interface exposing the registry and the real auth contract."""
    iface = MagicMock()
    iface.model_registry = registry
    iface._is_authorized = lambda uid: uid == allowed

    async def _unauthorized(update: Any) -> None:
        """Send the fixed unauthorized reply."""
        await update.effective_message.reply_text("unauthorized")

    iface._send_unauthorized = _unauthorized
    return iface


def _update(text: str, *, user_id: int = 42, command_len: int | None = None) -> tuple[Any, list[str]]:
    """Fake command update carrying ``text`` and its leading bot_command entity."""
    replies: list[str] = []

    async def _reply(body: str, **kwargs: Any) -> None:
        """Record the reply text."""
        replies.append(body)

    length = command_len if command_len is not None else len(text.split(" ", 1)[0].split("\n", 1)[0])
    entity = MagicMock(type="bot_command", offset=0, length=length)
    message = MagicMock(text=text, entities=(entity,))
    message.reply_text = _reply
    update = MagicMock()
    update.effective_user = MagicMock(id=user_id)
    update.effective_message = message
    return update, replies


def _on_disk(store: ModelEffortStore, selector: str = "c/m") -> NamedEffort | ToggleEffort | None:
    """Reload the effort file from disk and return the saved intent for ``selector``."""
    fresh = ModelEffortStore(store.path)
    fresh.load()
    return fresh.get(selector)


def _run(iface: Any, text: str, **kwargs: Any) -> list[str]:
    """Invoke ``cmd_effort`` for ``text`` and return the sent replies."""
    update, replies = _update(text, **kwargs)
    ctx = MagicMock(args=["ignored"])
    asyncio.run(cmd_effort(iface, update, ctx))
    return replies


def test_bare_without_model_is_guidance_only(tmp_path: Path) -> None:
    """No active model: /models guidance only, nothing mutated."""
    registry, store = _build(tmp_path)
    assert _run(_iface(registry), "/effort") == [NO_MODEL]
    assert not store.path.exists()


def test_bare_shows_selector_saved_effective_note_and_ordered_choices(tmp_path: Path) -> None:
    """Bare command names the exact selector, default state, note and choices in map order."""
    registry, _ = _build(tmp_path)
    registry.select("c/m")
    (text,) = _run(_iface(registry), "/effort")
    assert "Model: <code>c/m</code>" in text
    assert "Saved: <code>default</code>" in text
    assert "Effective: <code>default</code>" in text
    assert "New runs only" in text
    assert (
        "Choices: <code>default</code> <code>low</code> <code>high</code> "
        "<code>toggle:on</code> <code>toggle:off</code>"
    ) in text
    assert "No public metadata" not in text


def test_bare_shows_saved_toggle_off_as_its_exact_choice(tmp_path: Path) -> None:
    """A saved boolean false renders ``toggle:off`` for both saved and effective."""
    registry, store = _build(tmp_path)
    registry.select("c/m")
    store.set("c/m", ToggleEffort(False))
    (text,) = _run(_iface(registry), "/effort")
    assert "Saved: <code>toggle:off</code>" in text
    assert "Effective: <code>toggle:off</code>" in text
    assert "no longer offered" not in text


def test_bare_distinguishes_obsolete_saved_intent_from_effective_default(tmp_path: Path) -> None:
    """A saved choice no longer advertised shows saved intent separately from default."""
    registry, store = _build(tmp_path)
    registry.select("c/m")
    store.set("c/m", NamedEffort("max"))
    (text,) = _run(_iface(registry), "/effort")
    assert "Saved: <code>max</code>" in text
    assert "Effective: <code>default</code>" in text
    assert "<i>Saved choice is no longer offered; using default.</i>" in text


def test_bare_without_public_snapshot_guides_to_models_and_keeps_default(tmp_path: Path) -> None:
    """No snapshot: /models refresh guidance, default still offered, no refresh attempted."""
    registry, _ = _build(tmp_path, snapshot=False)
    registry.select("c/m")
    (text,) = _run(_iface(registry), "/effort")
    assert "⚠️ <i>No public metadata for this model yet. Run /models to refresh; default remains available.</i>" in text
    assert "Choices: <code>default</code>\n" in text
    assert registry.public_snapshot() is None


def test_bare_unsupported_adapter_and_openai_toggle_only_offer_default_only(tmp_path: Path) -> None:
    """Unsupported adapter or an OpenAI toggle-only control offers only default, no notice."""
    for adapter, controls in (("google", ReasoningControls(effort_values=("high",))),
                              ("openai", ReasoningControls(toggle=True))):
        sub = tmp_path / adapter
        sub.mkdir()
        registry, _ = _build(sub, adapter, controls)
        registry.select("c/m")
        (text,) = _run(_iface(registry), "/effort")
        assert "Choices: <code>default</code>\n" in text
        assert "toggle:" not in text and "high" not in text
        assert "No public metadata" not in text


def test_bare_bounds_before_escaping_and_escapes_reserved_names(tmp_path: Path) -> None:
    """Values are bounded then HTML-escaped; reserved-looking names render as ``level:``."""
    long_name = "x" * 58 + "&&&&"
    controls = ReasoningControls(effort_values=("a<b>", long_name, "toggle:on"))
    registry, _ = _build(tmp_path, "openai", controls)
    registry.select("c/m")
    (text,) = _run(_iface(registry), "/effort")
    assert "<code>a&lt;b&gt;</code>" in text
    assert "<code>" + "x" * 58 + "&amp;…</code>" in text
    assert "<code>level:toggle:on</code>" in text
    assert "<code>toggle:on</code>" not in text


def test_bare_caps_many_choices_with_honest_overflow_note(tmp_path: Path) -> None:
    """A very long choice list is capped and the omitted count is stated."""
    names = tuple(f"{i:03d}" + "y" * 56 for i in range(120))
    registry, _ = _build(tmp_path, "openai", ReasoningControls(effort_values=names))
    registry.select("c/m")
    (text,) = _run(_iface(registry), "/effort")
    assert len(text) < 4096
    shown = sum(1 for name in names if f"<code>{name}</code>" in text)
    assert 0 < shown < len(names)
    assert f"(+{len(names) - shown} more; send /effort &lt;exact choice&gt; directly)" in text


def test_typed_named_choice_is_saved_before_confirmation(tmp_path: Path) -> None:
    """``/effort high`` persists the exact intent, then confirms for new runs only."""
    registry, store = _build(tmp_path)
    registry.select("c/m")
    (text,) = _run(_iface(registry), "/effort high")
    assert _on_disk(store) == NamedEffort("high")
    assert text.startswith("✅ Effort set to <code>high</code> for <code>c/m</code>.")
    assert "New runs only" in text


def test_typed_toggle_off_differs_from_named_off_and_default_clears(tmp_path: Path) -> None:
    """``toggle:off`` saves boolean false, ``off`` the named value; ``default`` clears."""
    registry, store = _build(tmp_path, controls=ReasoningControls(toggle=True, effort_values=("off",)))
    registry.select("c/m")
    iface = _iface(registry)
    _run(iface, "/effort toggle:off")
    assert _on_disk(store) == ToggleEffort(False)
    _run(iface, "/effort off")
    assert _on_disk(store) == NamedEffort("off")
    _run(iface, "/effort toggle:on")
    assert _on_disk(store) == ToggleEffort(True)
    (text,) = _run(iface, "/effort default")
    assert _on_disk(store) is None
    assert "Effort set to <code>default</code>" in text


def test_typed_reserved_prefix_requires_escaped_level_key(tmp_path: Path) -> None:
    """A named ``toggle:on`` is chosen only as ``level:toggle:on``, never by stripping."""
    registry, store = _build(tmp_path, "openai", ReasoningControls(effort_values=("toggle:on",)))
    registry.select("c/m")
    iface = _iface(registry)
    _run(iface, "/effort toggle:on")
    assert _on_disk(store) is None
    _run(iface, "/effort level:toggle:on")
    assert _on_disk(store) == NamedEffort("toggle:on")


def test_typed_remainder_keeps_whitespace_and_honours_bot_suffix(tmp_path: Path) -> None:
    """Exactly one separator is removed; advertised whitespace survives; ``@bot`` is parsed."""
    registry, store = _build(tmp_path, "openai", ReasoningControls(effort_values=(" deep think ", "high")))
    registry.select("c/m")
    iface = _iface(registry)
    _run(iface, "/effort@my_bot  deep think ")
    assert _on_disk(store) == NamedEffort(" deep think ")
    _run(iface, "/effort high ")
    assert _on_disk(store) == NamedEffort(" deep think ")
    _run(iface, "/effort@my_bot high")
    assert _on_disk(store) == NamedEffort("high")


def test_typed_invalid_choice_is_rejected_safely_with_current_choices(tmp_path: Path) -> None:
    """An unadvertised choice changes nothing and echoes it bounded/escaped with valid choices."""
    registry, store = _build(tmp_path)
    registry.select("c/m")
    store.set("c/m", NamedEffort("low"))
    typed = "<b>" + "z" * 300
    (text,) = _run(_iface(registry), f"/effort {typed}")
    assert _on_disk(store) == NamedEffort("low")
    assert "<b>" not in text and "z" * 61 not in text
    assert "❌ <code>&lt;b&gt;" in text
    assert "isn't a current choice for <code>c/m</code>" in text
    assert "Choices: <code>default</code> <code>low</code> <code>high</code>" in text
    assert "Send /effort to see current choices." in text


def test_typed_choice_is_bound_to_the_viewed_selection_revision(tmp_path: Path) -> None:
    """A selection change after the view is read fails safely and saves nothing."""
    registry, store = _build(tmp_path)
    registry.select("c/m")
    real_view = registry.view
    raced: list[bool] = []

    def _racing_view(*args: Any, **kwargs: Any) -> Any:
        """Return the real view, then change the selection once."""
        snapshot = real_view(*args, **kwargs)
        if not raced:
            raced.append(True)
            registry.select("c/n")
        return snapshot

    registry.view = _racing_view  # type: ignore[method-assign]
    (text,) = _run(_iface(registry), "/effort high")
    assert text == "❌ The active model changed. Send /effort again to see current choices."
    assert _on_disk(store, "c/m") is None and _on_disk(store, "c/n") is None


def test_typed_persistence_failure_is_safe_and_changes_nothing(tmp_path: Path) -> None:
    """A failed durable write reports fixed text, no OS detail, and keeps prior state."""
    root = tmp_path / "locked"
    root.mkdir()
    registry, store = _build(root)
    registry.select("c/m")
    store.set("c/m", NamedEffort("low"))
    root.chmod(0o500)
    try:
        (text,) = _run(_iface(registry), "/effort high")
    finally:
        root.chmod(0o700)
    assert text == "❌ Could not save your effort choice. Nothing changed — try again."
    assert registry.effort_state("c/m").saved == NamedEffort("low")
    assert _on_disk(store) == NamedEffort("low")


def test_typed_save_over_corrupt_file_confirms_recovery(tmp_path: Path) -> None:
    """A save that replaced a corrupt effort file says so honestly."""
    registry, store = _build(tmp_path)
    registry.select("c/m")
    store.path.write_text("not = [valid", encoding="utf-8")
    store.load()
    (text,) = _run(_iface(registry), "/effort high")
    assert text.startswith("✅ Recovered and set effort to <code>high</code> for <code>c/m</code>.")
    assert _on_disk(store) == NamedEffort("high")


def test_typed_without_model_is_guidance_only(tmp_path: Path) -> None:
    """No active model: typed choice gets guidance and nothing is written."""
    registry, store = _build(tmp_path)
    assert _run(_iface(registry), "/effort high") == [NO_MODEL]
    assert not store.path.exists()


def test_unauthorized_sender_is_rejected_without_mutation(tmp_path: Path) -> None:
    """The existing auth gate runs first; no effort or selection changes."""
    registry, store = _build(tmp_path)
    registry.select("c/m")
    before = registry.view().selection_revision
    assert _run(_iface(registry), "/effort high", user_id=7) == ["unauthorized"]
    assert not store.path.exists()
    assert registry.view().selection_revision == before


def test_trailing_separator_is_bare_and_entityless_text_still_parses(tmp_path: Path) -> None:
    """``/effort `` is the bare menu; without a command entity the first token is the command."""
    registry, store = _build(tmp_path)
    registry.select("c/m")
    iface = _iface(registry)
    (text,) = _run(iface, "/effort ")
    assert text.startswith("🧠 <b>Effort</b>")
    assert not store.path.exists()
    update, replies = _update("/effort@my_bot low")
    update.effective_message.entities = ()
    asyncio.run(cmd_effort(iface, update, MagicMock(args=[])))
    assert _on_disk(store) == NamedEffort("low")


# --- Panel fix round 1: typed save off the event loop (LOW1) and contained failures (LOW2) ---

UNKNOWN = "❌ Could not confirm the effort change. Send /effort to check the saved value."


def test_typed_save_runs_off_the_event_loop_thread(tmp_path: Path) -> None:
    """The durable effort save (fsync) never runs on the Telegram event-loop thread."""
    import threading

    registry, store = _build(tmp_path)
    registry.select("c/m")
    real = registry.set_effort
    threads: list[int] = []

    def _recording(*args: Any, **kwargs: Any) -> Any:
        """Record the calling thread, then save for real."""
        threads.append(threading.get_ident())
        return real(*args, **kwargs)

    registry.set_effort = _recording  # type: ignore[method-assign]
    (text,) = _run(_iface(registry), "/effort high")
    assert threads and threads[0] != threading.get_ident()
    assert text.startswith("✅")
    assert _on_disk(store) == NamedEffort("high")


def test_typed_unknown_registry_error_code_gets_fixed_reply(tmp_path: Path) -> None:
    """An unrecognised ModelRegistryError code gets the fixed 'could not confirm' reply."""
    from model_registry import ModelRegistryError

    registry, _ = _build(tmp_path)
    registry.select("c/m")

    def _fail(*args: Any, **kwargs: Any) -> Any:
        """Raise an unexpected registry code."""
        raise ModelRegistryError("credential_resolution_failed")

    registry.set_effort = _fail  # type: ignore[method-assign]
    assert _run(_iface(registry), "/effort high") == [UNKNOWN]


def test_typed_unexpected_exception_gets_fixed_reply_without_detail(tmp_path: Path) -> None:
    """Any other ordinary failure is contained without leaking exception text."""
    registry, _ = _build(tmp_path)
    registry.select("c/m")

    def _fail(*args: Any, **kwargs: Any) -> Any:
        """Raise with sensitive detail."""
        raise RuntimeError("sk-secret-detail")

    registry.set_effort = _fail  # type: ignore[method-assign]
    replies = _run(_iface(registry), "/effort high")
    assert replies == [UNKNOWN]
    assert "sk-secret-detail" not in "".join(replies)


def test_typed_save_cancellation_propagates(tmp_path: Path) -> None:
    """Cancellation is never converted into a reply."""
    import pytest

    registry, _ = _build(tmp_path)
    registry.select("c/m")

    def _cancel(*args: Any, **kwargs: Any) -> Any:
        """Simulate cancellation surfacing from the save."""
        raise asyncio.CancelledError

    registry.set_effort = _cancel  # type: ignore[method-assign]
    update, replies = _update("/effort high")
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(cmd_effort(_iface(registry), update, MagicMock(args=["ignored"])))
    assert replies == []
