"""Task 5.2: opaque, owner/revision-bound ``/effort`` inline callbacks.

The token cache is exercised directly with an injected clock; the callback
path runs against a real ``ModelRegistry`` and effort file (reusing 5.1's
builders), with only the Telegram transport faked.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from types import MappingProxyType
from typing import Any, Callable
from unittest.mock import AsyncMock, MagicMock

import pytest

from model_effort import ModelEffortStore, NamedEffort, ToggleEffort
from model_registry import ModelRegistry
from models_dev_schema import ReasoningControls
from telegram_commands import cmd_effort
from telegram_effort_tokens import EffortTokenCache
from tests.test_telegram_effort import _build, _iface, _on_disk, _update


def _zero_clock() -> float:
    """Injected monotonic clock frozen at zero."""
    return 0.0


class _Clock:
    """Injected, manually advanced monotonic clock."""

    def __init__(self, now: float = 0.0) -> None:
        """Start the clock at ``now``."""
        self.now = now

    def __call__(self) -> float:
        """Return the current fake time."""
        return self.now


def _allow_42_and_43(user_id: int) -> bool:
    """Auth policy admitting a second operator so ownership, not auth, is tested."""
    return user_id in (42, 43)


def test_effort_state_captures_the_selection_revision_coherently(tmp_path: Path) -> None:
    """``effort_state`` carries the selection revision read under the same lock."""
    registry, _ = _build(tmp_path)
    registry.select("c/m")
    registry.select("c/n")
    registry.select("c/m")
    assert registry.effort_state("c/m").selection_revision == registry.view().selection_revision


def _effort_iface(registry: ModelRegistry, tokens: EffortTokenCache | None = None) -> MagicMock:
    """5.1's fake interface plus a real effort token cache."""
    iface = _iface(registry)
    iface.effort_tokens = tokens if tokens is not None else EffortTokenCache(clock=_zero_clock)
    return iface


def _bare(iface: MagicMock, *, user_id: int = 42, chat_id: Any = 1001) -> tuple[str, Any]:
    """Send bare ``/effort`` and return the reply text and its ``reply_markup``."""
    update, _ = _update("/effort", user_id=user_id)
    update.effective_chat = MagicMock(id=chat_id)
    sent: list[tuple[str, Any]] = []

    async def _reply(body: str, **kwargs: Any) -> None:
        """Record the body and keyboard."""
        sent.append((body, kwargs.get("reply_markup")))

    update.effective_message.reply_text = _reply
    asyncio.run(cmd_effort(iface, update, MagicMock(args=[])))
    (reply,) = sent
    return reply


def _buttons(markup: Any) -> list[tuple[str, str]]:
    """Flatten a keyboard into ``(label, callback_data)`` pairs, asserting one per row."""
    assert all(len(row) == 1 for row in markup.inline_keyboard)
    return [(row[0].text, row[0].callback_data) for row in markup.inline_keyboard]


def test_bare_effort_offers_one_bound_button_per_choice_default_first(tmp_path: Path) -> None:
    """Buttons mirror the choices in order with friendly labels and bound opaque data."""
    registry, _ = _build(tmp_path)
    registry.select("c/m")
    iface = _effort_iface(registry)
    _, markup = _bare(iface)
    buttons = _buttons(markup)
    assert [label for label, _ in buttons] == ["Default", "low", "high", "Toggle: On", "Toggle: Off"]
    revision = registry.view().selection_revision
    resolved = [iface.effort_tokens.resolve(data, user_id=42, chat_id=1001) for _, data in buttons]
    assert [(r.selector, r.selection_revision, r.choice) for r in resolved] == [
        ("c/m", revision, key) for key in ("default", "low", "high", "toggle:on", "toggle:off")
    ]


def test_button_labels_are_plain_control_free_and_bounded(tmp_path: Path) -> None:
    """Labels are unescaped, control-stripped, ≤40 chars; ``level:`` keys show the name."""
    long_name = "Ω<b>&" + "z" * 60
    controls = ReasoningControls(effort_values=("a\nb\tc\x85d", long_name, "toggle:on"))
    registry, _ = _build(tmp_path, "openai", controls)
    registry.select("c/m")
    iface = _effort_iface(registry)
    labels_and_data = _buttons(_bare(iface)[1])
    labels = [label for label, _ in labels_and_data]
    assert labels == ["Default", "a b c d", "Ω<b>&" + "z" * 34 + "…", "toggle:on"]
    assert all(len(data.encode("utf-8")) <= 64 for _, data in labels_and_data)
    escaped = iface.effort_tokens.resolve(labels_and_data[3][1], user_id=42, chat_id=1001)
    assert escaped is not None and escaped.choice == "level:toggle:on"


def test_keyboard_caps_at_eight_buttons_and_text_keeps_the_typed_fallback(tmp_path: Path) -> None:
    """Many choices render at most eight buttons, default first; text keeps every route."""
    names = tuple(f"v{i}" for i in range(20))
    registry, _ = _build(tmp_path, "openai", ReasoningControls(effort_values=names))
    registry.select("c/m")
    text, markup = _bare(_effort_iface(registry))
    assert [label for label, _ in _buttons(markup)] == ["Default", *names[:7]]
    assert "<code>v19</code>" in text


def test_small_cache_capacity_caps_buttons_so_default_is_never_self_evicted(tmp_path: Path) -> None:
    """A tiny injected cache limits visible buttons; every rendered button still resolves."""
    registry, _ = _build(tmp_path)
    registry.select("c/m")
    iface = _effort_iface(registry, EffortTokenCache(max_entries=3, clock=_zero_clock))
    buttons = _buttons(_bare(iface)[1])
    assert [label for label, _ in buttons] == ["Default", "low", "high"]
    assert all(iface.effort_tokens.resolve(data, user_id=42, chat_id=1001) for _, data in buttons)


def test_no_keyboard_without_real_principals_or_on_typed_outcomes(tmp_path: Path) -> None:
    """Placeholder chat ids fail closed; typed saves never attach a keyboard."""
    registry, _ = _build(tmp_path)
    registry.select("c/m")
    iface = _effort_iface(registry)
    assert _bare(iface, chat_id=True)[1] is None
    assert _bare(iface, chat_id=None)[1] is None
    update, _ = _update("/effort high")
    markups: list[Any] = []

    async def _reply(body: str, **kwargs: Any) -> None:
        """Record any keyboard."""
        markups.append(kwargs.get("reply_markup"))

    update.effective_message.reply_text = _reply
    asyncio.run(cmd_effort(iface, update, MagicMock(args=[])))
    assert markups == [None]


REOPEN = "⌛ This selection is no longer valid. Send /effort to see current choices."
SAVE_FAILED = "❌ Could not save your effort choice. Nothing changed — try again."


def _press(iface: MagicMock, data: object, *, user_id: Any = 42, chat_id: Any = 1001) -> MagicMock:
    """Run ``cb_effort_select`` for one button press and return the fake query."""
    from telegram_callbacks import cb_effort_select

    query = MagicMock()
    query.data = data
    query.from_user = MagicMock(id=user_id)
    query.message = MagicMock()
    query.message.chat = MagicMock(id=chat_id)
    query.answer = AsyncMock()
    query.edit_message_text = AsyncMock()
    update = MagicMock(callback_query=query)
    asyncio.run(cb_effort_select(iface, update, MagicMock()))
    return query


def _query(data: object, *, user_id: int = 42, chat_id: int = 1001) -> MagicMock:
    """Build one fake callback query from ``user_id`` in ``chat_id``."""
    query = MagicMock(data=data, answer=AsyncMock(), edit_message_text=AsyncMock())
    query.from_user = MagicMock(id=user_id)
    query.message.chat = MagicMock(id=chat_id)
    return query


def _edited(query: MagicMock) -> str:
    """Return the single edit's text, asserting it carries no keyboard."""
    query.edit_message_text.assert_awaited_once()
    args, kwargs = query.edit_message_text.call_args
    assert kwargs.get("reply_markup") is None
    return args[0]


def _keyboard(iface: MagicMock) -> dict[str, str]:
    """Send bare ``/effort`` and map each button label to its callback data."""
    return dict(_buttons(_bare(iface)[1]))


def test_pressing_a_button_saves_durably_then_confirms_without_keyboard(tmp_path: Path) -> None:
    """A valid press persists through the registry and reuses 5.1's success copy."""
    registry, store = _build(tmp_path)
    registry.select("c/m")
    iface = _effort_iface(registry)
    query = _press(iface, _keyboard(iface)["high"])
    assert _on_disk(store) == NamedEffort("high")
    assert _edited(query).startswith("✅ Effort set to <code>high</code> for <code>c/m</code>.")
    query.answer.assert_awaited()


def test_stale_tokens_fail_alike_change_nothing_and_spare_the_owner(tmp_path: Path) -> None:
    """Malformed/unknown/expired/foreign presses all reopen generically without mutation."""
    registry, store = _build(tmp_path)
    registry.select("c/m")
    clock = _Clock()
    iface = _effort_iface(registry, EffortTokenCache(ttl_seconds=60.0, clock=clock))
    data = _keyboard(iface)["high"]
    for bad, user, chat in ((None, 42, 1001), ("effortsel:!!", 42, 1001), ("effortsel:" + "A" * 22, 42, 1001),
                            (data, 43, 1001), (data, 42, 2002), (data, 42, True)):
        if user == 43:
            iface._is_authorized = _allow_42_and_43
        assert _edited(_press(iface, bad, user_id=user, chat_id=chat)) == REOPEN
    assert not store.path.exists()
    assert _edited(_press(iface, data)).startswith("✅ Effort set to <code>high</code>")
    clock.now = 60.0
    assert _edited(_press(iface, data)) == REOPEN
    assert _on_disk(store) == NamedEffort("high")


def test_unauthorized_press_is_refused_before_any_token_or_store_work(tmp_path: Path) -> None:
    """The auth decorator runs first: alert only, no edit, no token lookup, no save."""
    registry, store = _build(tmp_path)
    registry.select("c/m")
    tokens = MagicMock(spec=EffortTokenCache)
    iface = _effort_iface(registry, tokens)
    query = _press(iface, "effortsel:abc", user_id=7)
    query.answer.assert_awaited_once_with("⛔ Not authorized.", show_alert=True)
    query.edit_message_text.assert_not_awaited()
    tokens.resolve.assert_not_called()
    assert not store.path.exists()


def test_missing_token_cache_reopens_generically(tmp_path: Path) -> None:
    """Without an effort token owner the press reopens and saves nothing."""
    registry, store = _build(tmp_path)
    registry.select("c/m")
    iface = _effort_iface(registry)
    data = _keyboard(iface)["high"]
    iface.effort_tokens = None
    assert _edited(_press(iface, data)) == REOPEN
    assert not store.path.exists()


def test_changed_model_even_away_and_back_rejects_via_revision(tmp_path: Path) -> None:
    """A selection change after rendering (also back to the same model) reopens, no save."""
    registry, store = _build(tmp_path)
    registry.select("c/m")
    iface = _effort_iface(registry)
    keyboard = _keyboard(iface)
    registry.select("c/n")
    assert _edited(_press(iface, keyboard["high"])) == REOPEN
    registry.select("c/m")
    assert _edited(_press(iface, keyboard["low"])) == REOPEN
    assert _on_disk(store, "c/m") is None and _on_disk(store, "c/n") is None


def _refreshable(
    tmp_path: Path, values: tuple[str, ...]
) -> tuple[ModelRegistry, ModelEffortStore, Callable[[tuple[str, ...]], None]]:
    """Real registry plus a function running a successful public refresh to new values."""
    from models_dev_cache import CachedSnapshot, ModelsDevCache
    from models_dev_catalog import ModelsDevCatalog
    from models_dev_fetch import FetchResult, PreviousSnapshot
    from models_dev_schema import PublicCatalog, PublicModelMetadata, PublicProvider
    from tests.model_stores import ModelStores
    from tests.test_telegram_effort import Conn, Discovery, _resolve

    def _catalog(effort_values: tuple[str, ...]) -> PublicCatalog:
        """Public catalog where ollama-cloud model ``m`` advertises ``effort_values``."""
        meta = PublicModelMetadata(reasoning=True, reasoning_controls=ReasoningControls(effort_values=effort_values))
        provider = PublicProvider("ollama-cloud", MappingProxyType({"m": meta}), None)
        return PublicCatalog(MappingProxyType({"ollama-cloud": provider}))

    feed: list[Any] = [_catalog(values)]

    def _fetch(previous: PreviousSnapshot | None) -> FetchResult:
        """Successful public fetch returning the current feed catalog."""
        return FetchResult("updated", feed[0], None)

    cache = ModelsDevCache(tmp_path / "models-dev.json")
    assert cache.write(CachedSnapshot(feed[0], 1.0, None))
    public = ModelsDevCatalog(cache, fetch=_fetch)
    store = ModelEffortStore(tmp_path / "model-effort.toml")
    registry = ModelStores.at(tmp_path).registry(
        {"c": Conn("c", "ollama", "https://ollama.com")}, Discovery(), _resolve,
        effort_store=store, public_catalog=public,
    )

    def _refresh_to(effort_values: tuple[str, ...]) -> None:
        """Run one successful public models.dev refresh advertising ``effort_values``."""
        feed[0] = _catalog(effort_values)
        public.refresh()

    return registry, store, _refresh_to


def test_option_removed_by_public_refresh_after_render_is_rejected(tmp_path: Path) -> None:
    """A really rendered ``high`` button is rejected once a successful refresh drops it."""
    registry, store, refresh_to = _refreshable(tmp_path, ("low", "high"))
    registry.select("c/m")
    store.set("c/m", NamedEffort("low"))
    iface = _effort_iface(registry)
    data = _keyboard(iface)["high"]
    revision = registry.view().selection_revision
    before = store.path.read_bytes()
    refresh_to(("low",))
    assert "high" not in registry.effort_state("c/m").choices
    assert registry.view().selection_revision == revision
    assert _edited(_press(iface, data)) == REOPEN
    assert store.path.read_bytes() == before
    assert registry.effort_state("c/m").saved == NamedEffort("low")


def test_default_button_works_without_metadata_and_clears_saved_choice(tmp_path: Path) -> None:
    """No snapshot still offers ``Default``; pressing it clears a saved choice."""
    registry, store = _build(tmp_path, snapshot=False)
    registry.select("c/m")
    store.set("c/m", NamedEffort("high"))
    iface = _effort_iface(registry)
    keyboard = _keyboard(iface)
    assert list(keyboard) == ["Default"]
    assert _edited(_press(iface, keyboard["Default"])).startswith("✅ Effort set to <code>default</code>")
    assert _on_disk(store) is None


def test_valid_saves_keep_tokens_live_and_last_success_wins(tmp_path: Path) -> None:
    """Effort saves keep the revision; concurrent presses both commit, last commit wins."""
    from telegram_callbacks import cb_effort_select

    registry, store = _build(tmp_path)
    registry.select("c/m")
    iface = _effort_iface(registry)
    keyboard = _keyboard(iface)
    revision = registry.view().selection_revision
    _press(iface, keyboard["low"])
    _press(iface, keyboard["high"])
    assert _on_disk(store) == NamedEffort("high")
    _press(iface, keyboard["low"])
    assert _on_disk(store) == NamedEffort("low")

    commits: list[Any] = []
    real_commit = store._commit

    def _recording_commit(updated: dict[str, Any]) -> Any:
        """Run the real durable commit, then record what it committed."""
        result = real_commit(updated)
        commits.append(updated.get("c/m"))
        return result

    store._commit = _recording_commit  # type: ignore[method-assign]

    async def _both() -> list[MagicMock]:
        """Press two different buttons concurrently."""
        queries = [_query(keyboard["Toggle: On"]), _query(keyboard["Toggle: Off"])]
        await asyncio.gather(*(cb_effort_select(iface, MagicMock(callback_query=q), MagicMock()) for q in queries))
        return queries

    queries = asyncio.run(_both())
    assert registry.view().selection_revision == revision
    assert all(_edited(q).startswith("✅ Effort set to") for q in queries)
    assert sorted(commits, key=repr) == sorted([ToggleEffort(True), ToggleEffort(False)], key=repr)
    assert _on_disk(store) == commits[-1]
    assert registry.effort_state("c/m").saved == commits[-1]


def test_persistence_failure_never_shows_success_and_changes_nothing(tmp_path: Path) -> None:
    """A failed durable write shows 5.1's failure copy; file and memory keep the old value."""
    root = tmp_path / "locked"
    root.mkdir()
    registry, store = _build(root)
    registry.select("c/m")
    store.set("c/m", NamedEffort("low"))
    iface = _effort_iface(registry)
    data = _keyboard(iface)["high"]
    root.chmod(0o500)
    try:
        query = _press(iface, data)
    finally:
        root.chmod(0o700)
    assert _edited(query) == SAVE_FAILED
    assert registry.effort_state("c/m").saved == NamedEffort("low")
    assert _on_disk(store) == NamedEffort("low")


def test_press_over_corrupt_file_confirms_recovery(tmp_path: Path) -> None:
    """A press that replaced a corrupt effort file reuses the recovered confirmation."""
    registry, store = _build(tmp_path)
    registry.select("c/m")
    iface = _effort_iface(registry)
    data = _keyboard(iface)["high"]
    store.path.write_text("not = [valid", encoding="utf-8")
    store.load()
    text = _edited(_press(iface, data))
    assert text.startswith("✅ Recovered and set effort to <code>high</code> for <code>c/m</code>.")
    assert _on_disk(store) == NamedEffort("high")


def test_failed_edit_keeps_the_durable_save_and_never_saves_twice(tmp_path: Path) -> None:
    """A Telegram edit error after saving neither rolls back nor repeats the write."""
    registry, store = _build(tmp_path)
    registry.select("c/m")
    iface = _effort_iface(registry)
    data = _keyboard(iface)["high"]
    calls: list[str] = []
    real_set = registry.set_effort

    def _counting(*args: Any, **kwargs: Any) -> Any:
        """Count registry saves."""
        calls.append(args[1])
        return real_set(*args, **kwargs)

    registry.set_effort = _counting  # type: ignore[method-assign]
    from telegram.error import BadRequest
    from telegram_callbacks import cb_effort_select

    query = MagicMock(data=data, answer=AsyncMock(), edit_message_text=AsyncMock(side_effect=BadRequest("x")))
    query.from_user = MagicMock(id=42)
    query.message.chat = MagicMock(id=1001)
    asyncio.run(cb_effort_select(iface, MagicMock(callback_query=query), MagicMock()))
    assert calls == ["high"]
    assert _on_disk(store) == NamedEffort("high")


def test_interface_owns_an_effort_token_cache_and_routes_its_prefix() -> None:
    """``TelegramInterface`` creates the cache and registers the ``effortsel:`` handler."""
    import re

    from telegram_interface import TelegramInterface
    from tests.test_telegram_command_surface import TestJobDetailsRegistration

    config = {"telegram": {"bot_token": "fake:token", "allowed_user_ids": [42]}}
    iface = TelegramInterface(config, MagicMock(return_value="done"), model_registry=MagicMock())
    assert isinstance(iface.effort_tokens, EffortTokenCache)
    patterns = TestJobDetailsRegistration()._registered_callback_patterns()
    data = EffortTokenCache().issue("c/m", 1, "high", user_id=1, chat_id=2)
    assert [p for p in patterns if re.search(p, data)] == ["^effortsel:"]


def test_issued_token_is_opaque_bounded_and_resolves_for_its_owner(monkeypatch: pytest.MonkeyPatch) -> None:
    """Callback data is exactly prefix + random id; bindings live only in the cache."""
    import telegram_effort_tokens

    def _token(nbytes: int) -> str:
        """Deterministic valid url-safe token that itself contains ``42``."""
        assert nbytes == 16
        return "tok42tok42tok42tok42xy"

    monkeypatch.setattr(telegram_effort_tokens.secrets, "token_urlsafe", _token)
    cache = EffortTokenCache(clock=_zero_clock)
    selector = "conn/модель\n<&>" + "é" * 80
    choice = "level:toggle:on" + "\x00" * 50
    data = cache.issue(selector, 3, choice, user_id=42, chat_id=1001)
    assert data == "effortsel:tok42tok42tok42tok42xy"
    assert len(data.encode("utf-8")) <= 64
    issuance = cache.resolve(data, user_id=42, chat_id=1001)
    assert issuance is not None
    assert (issuance.selector, issuance.selection_revision, issuance.choice) == (selector, 3, choice)
    assert (issuance.user_id, issuance.chat_id) == (42, 1001)


def test_token_expires_exactly_at_ttl() -> None:
    """A token resolves just before its TTL and is unknown at exactly the TTL."""
    clock = _Clock(100.0)
    cache = EffortTokenCache(ttl_seconds=60.0, clock=clock)
    data = cache.issue("c/m", 1, "high", user_id=42, chat_id=1001)
    clock.now = 159.999
    assert cache.resolve(data, user_id=42, chat_id=1001) is not None
    clock.now = 160.0
    assert cache.resolve(data, user_id=42, chat_id=1001) is None


def test_malformed_unknown_and_foreign_attempts_fail_alike_and_spare_the_owner() -> None:
    """Every invalid redemption is ``None``; the owner's token keeps working afterwards."""
    cache = EffortTokenCache(clock=_zero_clock)
    data = cache.issue("c/m", 1, "high", user_id=42, chat_id=1001)
    for bad in (None, 7, "", "effortsel:", "effortsel:!!", "modelsel:" + data[10:], data + "x" * 64,
                "effortsel:" + "A" * 22):
        assert cache.resolve(bad, user_id=42, chat_id=1001) is None
    assert cache.resolve(data, user_id=7, chat_id=1001) is None
    assert cache.resolve(data, user_id=42, chat_id=2002) is None
    assert cache.resolve(data, user_id=42, chat_id=1001) is not None


def test_cache_is_bounded_and_evicts_oldest() -> None:
    """Beyond ``max_entries`` the oldest issuance is evicted and resolves as unknown."""
    cache = EffortTokenCache(max_entries=2, clock=_zero_clock)
    first = cache.issue("c/m", 1, "default", user_id=42, chat_id=1001)
    second = cache.issue("c/m", 1, "low", user_id=42, chat_id=1001)
    third = cache.issue("c/m", 1, "high", user_id=42, chat_id=1001)
    assert cache.resolve(first, user_id=42, chat_id=1001) is None
    assert cache.resolve(second, user_id=42, chat_id=1001) is not None
    assert cache.resolve(third, user_id=42, chat_id=1001) is not None
    assert cache.capacity == 2


UNKNOWN = "❌ Could not confirm the effort change. Send /effort to check the saved value."
SECRET = "SECRET-c/m-high-effortsel"


def test_unexpected_registry_failure_is_contained_with_unknown_outcome_copy(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """An unexpected registry error is acknowledged with honest copy and leaks nothing."""
    registry, _ = _build(tmp_path)
    registry.select("c/m")
    iface = _effort_iface(registry)
    data = _keyboard(iface)["high"]

    def _boom(*args: Any, **kwargs: Any) -> None:
        """Fail with sensitive text in the exception."""
        raise RuntimeError(SECRET)

    registry.set_effort = _boom  # type: ignore[method-assign]
    caplog.set_level(logging.DEBUG)
    query = _press(iface, data)
    assert _edited(query) == UNKNOWN
    query.answer.assert_awaited_once_with()
    assert SECRET not in caplog.text and data not in caplog.text
    assert all(record.exc_info is None for record in caplog.records)


def test_registry_cancellation_propagates(tmp_path: Path) -> None:
    """Cancellation is never swallowed as an ordinary failure."""
    registry, _ = _build(tmp_path)
    registry.select("c/m")
    iface = _effort_iface(registry)
    data = _keyboard(iface)["high"]

    def _cancel(*args: Any, **kwargs: Any) -> None:
        """Simulate cancellation inside the registry call."""
        raise asyncio.CancelledError

    registry.set_effort = _cancel  # type: ignore[method-assign]
    with pytest.raises(asyncio.CancelledError):
        _press(iface, data)


def test_ack_failure_with_sensitive_text_is_logged_with_a_fixed_label(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A failing acknowledgement never logs its exception text and the edit still happens."""
    from telegram.error import TelegramError
    from telegram_callbacks import cb_effort_select

    registry, store = _build(tmp_path)
    registry.select("c/m")
    iface = _effort_iface(registry)
    data = _keyboard(iface)["high"]
    query = _query(data)
    query.answer = AsyncMock(side_effect=TelegramError(SECRET))
    caplog.set_level(logging.DEBUG)
    asyncio.run(cb_effort_select(iface, MagicMock(callback_query=query), MagicMock()))
    assert SECRET not in caplog.text
    assert all(record.exc_info is None for record in caplog.records)
    assert _edited(query).startswith("✅ Effort set to <code>high</code>")
    assert _on_disk(store) == NamedEffort("high")


def test_non_telegram_edit_error_is_not_swallowed(tmp_path: Path) -> None:
    """Only Telegram API errors from the edit are tolerated; others propagate."""
    from telegram_callbacks import cb_effort_select

    registry, store = _build(tmp_path)
    registry.select("c/m")
    iface = _effort_iface(registry)
    query = _query(_keyboard(iface)["high"])
    query.edit_message_text = AsyncMock(side_effect=RuntimeError("bug"))
    with pytest.raises(RuntimeError):
        asyncio.run(cb_effort_select(iface, MagicMock(callback_query=query), MagicMock()))
    assert _on_disk(store) == NamedEffort("high")


def test_non_ascii_or_unencodable_callback_data_resolves_as_unknown() -> None:
    """A lone surrogate or any non-ASCII payload is rejected uniformly, never raising."""
    cache = EffortTokenCache(clock=_zero_clock)
    for bad in ("effortsel:\ud800", "effortsel:é" + "A" * 20, "\ud800"):
        assert cache.resolve(bad, user_id=42, chat_id=1001) is None


def test_unencodable_callback_data_gets_generic_reopen(tmp_path: Path) -> None:
    """The callback path turns an unencodable payload into the generic reopen text."""
    registry, store = _build(tmp_path)
    registry.select("c/m")
    iface = _effort_iface(registry)
    assert _edited(_press(iface, "effortsel:\ud800")) == REOPEN
    assert not store.path.exists()
