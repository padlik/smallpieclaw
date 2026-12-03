"""Temporary-file tests for the durable per-model effort preference store."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from model_effort import (
    EffortStoreError,
    ModelEffortStore,
    NamedEffort,
    ToggleEffort,
)
from model_settings import ModelPreference


def _store(tmp_path: Path) -> ModelEffortStore:
    """Return a store bound to a temporary protected-config file."""
    return ModelEffortStore(tmp_path / "cfg" / "model-effort.toml")


# --- typed intent ---------------------------------------------------------


def test_named_and_toggle_intents_are_distinct_types() -> None:
    """Named 'off' is not a disabled toggle; booleans are not names."""
    assert NamedEffort("off") != ToggleEffort(False)
    with pytest.raises(EffortStoreError):
        NamedEffort("")
    with pytest.raises(EffortStoreError):
        ToggleEffort("false")  # type: ignore[arg-type]


def test_named_value_preserves_reserved_prefix_strings(tmp_path: Path) -> None:
    """Advertised values are stored exactly, even ones that look reserved."""
    store = _store(tmp_path)
    store.load()
    store.set("acct/model", NamedEffort("env:max"))
    reloaded = _store(tmp_path)
    reloaded.load()
    assert reloaded.get("acct/model") == NamedEffort("env:max")


# --- missing / restore ----------------------------------------------------


def test_missing_file_defaults_and_is_not_created(tmp_path: Path) -> None:
    """A missing file means every pair defaults; loading never writes."""
    store = _store(tmp_path)
    result = store.load()
    assert result.status == "missing"
    assert store.get("acct/model") is None
    assert not store.path.exists()
    assert not store.path.parent.exists()


def test_constructor_does_not_touch_filesystem(tmp_path: Path) -> None:
    """Binding a path performs no I/O."""
    store = _store(tmp_path)
    assert not store.path.parent.exists()
    assert store.get("acct/model") is None


def test_switch_and_restart_restore_each_models_intent(tmp_path: Path) -> None:
    """Per-model intents survive switching between models and a restart."""
    store = _store(tmp_path)
    store.load()
    store.set("a/one", NamedEffort("high"))
    store.set("b/two", ToggleEffort(True))
    store.set("c/three", ToggleEffort(False))
    restarted = _store(tmp_path)
    assert restarted.load().status == "valid"
    assert restarted.get("a/one") == NamedEffort("high")
    assert restarted.get("b/two") == ToggleEffort(True)
    assert restarted.get("c/three") == ToggleEffort(False)
    assert restarted.get("a/other") is None


def test_default_deletes_key_durably(tmp_path: Path) -> None:
    """Clearing to default removes the key on disk and in memory."""
    store = _store(tmp_path)
    store.load()
    store.set("a/one", NamedEffort("high"))
    store.set("a/two", NamedEffort("low"))
    store.clear("a/one")
    assert store.get("a/one") is None
    restarted = _store(tmp_path)
    restarted.load()
    assert restarted.get("a/one") is None
    assert restarted.get("a/two") == NamedEffort("low")
    assert "a/one" not in store.path.read_text(encoding="utf-8")


def test_file_is_versioned_and_private(tmp_path: Path) -> None:
    """The file declares its schema version and is owner-only."""
    store = _store(tmp_path)
    store.load()
    store.set("a/one", NamedEffort("high"))
    assert store.path.read_text(encoding="utf-8").startswith("version = 1\n")
    assert (os.stat(store.path).st_mode & 0o777) == 0o600


# --- identity / quoting ---------------------------------------------------


def test_accounts_sharing_public_identity_are_isolated(tmp_path: Path) -> None:
    """Keys use configured connection identity, not the public model id."""
    store = _store(tmp_path)
    store.load()
    store.set("work/claude-x", NamedEffort("high"))
    restarted = _store(tmp_path)
    restarted.load()
    assert restarted.get("work/claude-x") == NamedEffort("high")
    assert restarted.get("home/claude-x") is None


@pytest.mark.parametrize(
    "selector",
    [
        "proxy/vendor/model:free",
        'acct/we"ird\\name',
        "acct/модель-☃",
        "acct/a = b # c [d]",
    ],
)
def test_special_character_selectors_round_trip(tmp_path: Path, selector: str) -> None:
    """Slashes after the first, quotes, Unicode and TOML syntax survive."""
    store = _store(tmp_path)
    store.load()
    store.set(selector, NamedEffort('x"y'))
    restarted = _store(tmp_path)
    assert restarted.load().status == "valid"
    assert restarted.get(selector) == NamedEffort('x"y')
    assert restarted.preferences == {selector: NamedEffort('x"y')}


@pytest.mark.parametrize("selector", ["noslash", "/up", "acct/", "bad id/x", "acct/\x01"])
def test_invalid_selector_rejected_before_filesystem(tmp_path: Path, selector: str) -> None:
    """Selectors outside the model-selection contract never reach disk."""
    store = _store(tmp_path)
    store.load()
    with pytest.raises(EffortStoreError):
        store.set(selector, NamedEffort("high"))
    assert not store.path.parent.exists()


# --- save before publish --------------------------------------------------


def test_write_failure_preserves_prior_bytes_and_memory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A failed replace leaves file bytes and in-memory intent unchanged."""
    store = _store(tmp_path)
    store.load()
    store.set("a/one", NamedEffort("high"))
    before = store.path.read_bytes()

    def boom(*_args: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(EffortStoreError) as excinfo:
        store.set("a/one", NamedEffort("low"))
    assert excinfo.value.code == "write_failed"
    with pytest.raises(EffortStoreError):
        store.clear("a/one")
    assert store.path.read_bytes() == before
    assert store.get("a/one") == NamedEffort("high")
    assert [p.name for p in store.path.parent.iterdir()] == [store.path.name]


def test_serialization_failure_preserves_prior_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Encoding errors surface before any write or publication."""
    import model_effort

    store = _store(tmp_path)
    store.load()
    store.set("a/one", ToggleEffort(True))
    before = store.path.read_bytes()

    def broken(_prefs: object) -> bytes:
        raise ValueError("boom")

    monkeypatch.setattr(model_effort, "_serialize", broken)
    with pytest.raises(EffortStoreError) as excinfo:
        store.set("a/one", ToggleEffort(False))
    assert excinfo.value.code == "write_failed"
    assert store.path.read_bytes() == before
    assert store.get("a/one") == ToggleEffort(True)


def test_preferences_view_is_read_only(tmp_path: Path) -> None:
    """Callers cannot mutate published intent without a durable save."""
    store = _store(tmp_path)
    store.load()
    store.set("a/one", NamedEffort("high"))
    with pytest.raises(TypeError):
        store.preferences["a/one"] = NamedEffort("low")  # type: ignore[index]


# --- corrupt / recovery ---------------------------------------------------

_CORRUPT = [
    b"\xff\xfe not utf-8",
    b"version = [",
    b'version = 2\n[preferences]\n"a/one" = { kind = "named", value = "high" }\n',
    b'[preferences]\n"a/one" = { kind = "named", value = "high" }\n',
    b"version = true\n[preferences]\n",
    b'version = 1\nextra = 1\n[preferences]\n',
    b'version = 1\npreferences = "x"\n',
    b'version = 1\n[preferences]\n"a/one" = { kind = "named" }\n',
    b'version = 1\n[preferences]\n"a/one" = { kind = "named", value = "" }\n',
    b'version = 1\n[preferences]\n"a/one" = { kind = "toggle", enabled = "yes" }\n',
    b'version = 1\n[preferences]\n"a/one" = { kind = "off" }\n',
    b'version = 1\n[preferences]\n"a/one" = { kind = "named", value = "x", extra = 1 }\n',
    b'version = 1\n[preferences]\n"a/one" = "high"\n',
    b'version = 1\n[preferences]\n"noslash" = { kind = "toggle", enabled = true }\n',
    b'version = 1\n[preferences]\n"env:x/y" = { kind = "toggle", enabled = true }\n',
]


@pytest.mark.parametrize("content", _CORRUPT)
def test_corrupt_file_defaults_warns_and_preserves_bytes(
    tmp_path: Path, content: bytes, caplog: pytest.LogCaptureFixture
) -> None:
    """Invalid files yield defaults plus a bounded warning; bytes untouched."""
    store = _store(tmp_path)
    store.path.parent.mkdir(parents=True)
    store.path.write_bytes(content)
    with caplog.at_level("WARNING", logger="model_effort"):
        result = store.load()
    assert result.status == "corrupt"
    assert store.preferences == {}
    assert store.path.read_bytes() == content
    assert [p.name for p in store.path.parent.iterdir()] == [store.path.name]
    messages = [r.getMessage() for r in caplog.records if r.name == "model_effort"]
    assert len(messages) == 1
    assert "high" not in messages[0] and "a/one" not in messages[0]


def test_unreadable_file_is_corrupt_not_crash(tmp_path: Path) -> None:
    """A directory in place of the file is reported corrupt, never raised."""
    store = _store(tmp_path)
    store.path.mkdir(parents=True)
    assert store.load().status == "corrupt"
    assert store.path.is_dir()


def test_deliberate_save_recovers_corrupt_file_without_touching_selection(tmp_path: Path) -> None:
    """An authorized save replaces corrupt effort state and says so."""
    selection = ModelPreference(tmp_path / "cfg" / "model-selection.toml")
    selection.path.parent.mkdir(parents=True)
    selection.path.write_bytes(b"model = [broken")
    store = _store(tmp_path)
    store.path.write_bytes(b"version = [")
    assert store.load().status == "corrupt"
    assert store.recovery_pending is True

    result = store.set("a/one", NamedEffort("high"))

    assert result.status == "recovered"
    assert store.recovery_pending is False
    assert store.set("a/two", ToggleEffort(True)).status == "saved"
    restarted = _store(tmp_path)
    assert restarted.load().status == "valid"
    assert restarted.preferences == {"a/one": NamedEffort("high"), "a/two": ToggleEffort(True)}
    assert selection.path.read_bytes() == b"model = [broken"
    assert selection.load().status == "corrupt"


def test_failed_recovery_keeps_corrupt_bytes_and_pending(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A failed recovery attempt changes nothing."""
    store = _store(tmp_path)
    store.path.parent.mkdir(parents=True)
    store.path.write_bytes(b"version = [")
    store.load()
    monkeypatch.setattr(os, "replace", lambda *_a: (_ for _ in ()).throw(OSError("x")))
    with pytest.raises(EffortStoreError):
        store.clear("a/one")
    assert store.path.read_bytes() == b"version = ["
    assert store.recovery_pending is True


def test_stale_intent_is_kept_verbatim(tmp_path: Path) -> None:
    """Obsolete choices for unrelated models are neither erased nor rewritten."""
    store = _store(tmp_path)
    store.load()
    store.set("gone/old-model", NamedEffort("ultra"))
    store.set("a/one", ToggleEffort(True))
    store.clear("a/one")
    restarted = _store(tmp_path)
    restarted.load()
    assert restarted.preferences == {"gone/old-model": NamedEffort("ultra")}


def test_load_never_rewrites_valid_file(tmp_path: Path) -> None:
    """Loading a valid, hand-formatted file leaves its bytes unchanged."""
    store = _store(tmp_path)
    store.path.parent.mkdir(parents=True)
    content = b'# mine\nversion = 1\n\n[preferences]\n"a/one" = {kind="named",value="high"}\n'
    store.path.write_bytes(content)
    assert store.load().status == "valid"
    assert store.get("a/one") == NamedEffort("high")
    assert store.path.read_bytes() == content


def test_untyped_intent_rejected_before_filesystem(tmp_path: Path) -> None:
    """Ambiguous strings such as 'off' are not accepted as intent."""
    store = _store(tmp_path)
    store.load()
    with pytest.raises(EffortStoreError):
        store.set("a/one", "off")  # type: ignore[arg-type]
    assert not store.path.parent.exists()


# --- exact named labels (fix round 1) -------------------------------------


def _round_trip(tmp_path: Path, name: str) -> None:
    """Save ``name`` and assert an exact reload from a fresh store."""
    store = _store(tmp_path)
    store.load()
    store.set("a/one", NamedEffort(name))
    restarted = _store(tmp_path)
    assert restarted.load().status == "valid"
    assert restarted.get("a/one") == NamedEffort(name)
    assert restarted.get("a/one").value == name  # type: ignore[union-attr]


def test_long_named_label_round_trips(tmp_path: Path) -> None:
    """Advertised names have no length cap (129+ characters accepted)."""
    _round_trip(tmp_path, "x" * 129)
    _round_trip(tmp_path, "y" * 5000)


@pytest.mark.parametrize("name", ["a\nb", "tab\there", "cr\r\nlf", "nul\x00x", "esc\x1b[0m"])
def test_control_containing_named_label_round_trips(tmp_path: Path, name: str) -> None:
    """Control characters in advertised names are kept, not dropped."""
    _round_trip(tmp_path, name)


def test_del_in_named_label_round_trips_as_valid_toml(tmp_path: Path) -> None:
    """U+007F must be escaped on write so the file stays valid TOML."""
    _round_trip(tmp_path, "del\x7fhere")
    assert "\x7f" not in _store(tmp_path).path.read_text(encoding="utf-8")


@pytest.mark.parametrize("name", [" high", "low ", "\tmid\n", 'q"uo\\te', "☃ максимум"])
def test_named_label_whitespace_quotes_unicode_preserved_exactly(tmp_path: Path, name: str) -> None:
    """Nonblank names keep surrounding whitespace, quotes and Unicode."""
    _round_trip(tmp_path, name)


@pytest.mark.parametrize("name", ["", " ", "\t\n", "null", "default"])
def test_blank_or_sentinel_named_label_rejected(tmp_path: Path, name: str) -> None:
    """Blank names and catalog null/default sentinels are never named intent."""
    with pytest.raises(EffortStoreError):
        NamedEffort(name)
