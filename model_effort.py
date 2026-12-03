"""Durable per-model effort preferences (``model-effort.toml``).

A separate, versioned map keyed by the canonical
``<configured-connection>/<exact-upstream>`` selector (first slash only), so
two accounts or proxies sharing a public model identity never share intent.
Values are typed: a named effort or a boolean toggle; *default* means no key.

The store records deliberate operator intent only. It never consults the live
catalog, never reinterprets obsolete choices and never writes on load. Only a
deliberate ``set``/``clear`` replaces the file, atomically (temporary file,
``fsync``, ``os.replace``) and *before* the in-memory map is published.
"""

from __future__ import annotations

import logging
import os
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Literal, Mapping, Union

try:
    import tomli as _tomllib  # type: ignore[import]
except ImportError:
    import tomllib as _tomllib  # type: ignore[no-redef]  # Python 3.11+

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1
_DEL_ESCAPE = "\\u007f"
# Same sentinels models_dev_schema never treats as selectable effort names.
_RESERVED_NAMES = frozenset({"null", "default"})


class EffortStoreError(ValueError):
    """A safe, categorized effort-preference failure exposing only a code."""

    def __init__(self, code: str) -> None:
        """Create an error carrying a stable, detail-free failure code."""
        self.code = code
        super().__init__(f"model effort {code.replace('_', ' ')}")


def _name(value: object) -> str:
    """Validate a named effort value, preserving it exactly.

    Mirrors the catalog's intrinsic rule for selectable names: a nonblank
    string that is not a ``null``/``default`` sentinel. No length, control
    character or whitespace normalization is applied, so any name the
    catalog ever advertised — including one now obsolete — stays storable.
    Whether a name is offered by the *current* model is checked by callers.
    """
    if not isinstance(value, str) or not value.strip() or value in _RESERVED_NAMES:
        raise EffortStoreError("invalid_effort")
    return value


@dataclass(frozen=True)
class NamedEffort:
    """A named effort option exactly as advertised (e.g. ``"high"``)."""

    value: str

    def __post_init__(self) -> None:
        """Reject blank names and ``null``/``default`` sentinels."""
        _name(self.value)


@dataclass(frozen=True)
class ToggleEffort:
    """A boolean on/off reasoning toggle."""

    enabled: bool

    def __post_init__(self) -> None:
        """Require a real ``bool``."""
        if type(self.enabled) is not bool:
            raise EffortStoreError("invalid_effort")


EffortIntent = Union[NamedEffort, ToggleEffort]


@dataclass(frozen=True)
class EffortLoadResult:
    """Outcome of reading the effort file (loading never writes)."""

    status: Literal["valid", "missing", "corrupt"]


@dataclass(frozen=True)
class EffortSaveResult:
    """Outcome of a deliberate save.

    ``recovered`` means the save replaced a corrupt/unreadable effort file, so
    callers can word the confirmation accordingly; otherwise ``saved``.
    """

    status: Literal["saved", "recovered"]


def _selector(value: object) -> str:
    """Validate one canonical selector using the model-selection contract."""
    # Deferred: model_settings imports model_registry, which will import this module.
    from model_settings import ModelSettingsError, _preference_selector

    try:
        return _preference_selector(value)
    except ModelSettingsError:
        raise EffortStoreError("invalid_model") from None


def _serialize(preferences: Mapping[str, EffortIntent]) -> bytes:
    """Encode the whole map as versioned TOML."""
    from model_settings import _quote  # Deferred to avoid an import cycle.

    lines = [f"version = {SCHEMA_VERSION}", "", "[preferences]"]
    for selector in sorted(preferences):
        intent = preferences[selector]
        if isinstance(intent, NamedEffort):
            # JSON escaping leaves DEL literal, which TOML forbids in strings.
            value = _quote(intent.value).replace("\x7f", _DEL_ESCAPE)
            body = f'kind = "named", value = {value}'
        else:
            body = f'kind = "toggle", enabled = {"true" if intent.enabled else "false"}'
        lines.append(f"{_quote(selector)} = {{ {body} }}")
    return ("\n".join(lines) + "\n").encode("utf-8")


def _intent(entry: object) -> EffortIntent:
    """Decode one typed entry; any deviation raises ``EffortStoreError``."""
    if isinstance(entry, dict):
        if entry.keys() == {"kind", "value"} and entry["kind"] == "named":
            return NamedEffort(entry["value"])
        if entry.keys() == {"kind", "enabled"} and entry["kind"] == "toggle":
            return ToggleEffort(entry["enabled"])
    raise EffortStoreError("invalid_effort")


def _parse(content: bytes) -> dict[str, EffortIntent]:
    """Decode and strictly validate a versioned effort file."""
    data = _tomllib.loads(content.decode("utf-8"))
    if (
        data.keys() != {"version", "preferences"}
        or type(data["version"]) is not int
        or data["version"] != SCHEMA_VERSION
        or not isinstance(data["preferences"], dict)
    ):
        raise EffortStoreError("invalid_version")
    return {_selector(selector): _intent(entry) for selector, entry in data["preferences"].items()}


class ModelEffortStore:
    """Deliberate per-model effort intent backed by ``model-effort.toml``."""

    def __init__(self, path: Path) -> None:
        """Bind the store to ``path`` without touching the filesystem."""
        self.path = Path(path)
        self._lock = threading.Lock()
        self._preferences: Mapping[str, EffortIntent] = MappingProxyType({})
        self._recovery_pending = False

    @property
    def recovery_pending(self) -> bool:
        """True after loading a corrupt file until a deliberate save replaces it."""
        return self._recovery_pending

    def load(self) -> EffortLoadResult:
        """Read the file into memory; never writes, backs up or repairs.

        A corrupt, unreadable or version-invalid file logs one bounded
        warning (no file content) and yields defaults for every model.
        """
        with self._lock:
            try:
                content = self.path.read_bytes()
            except FileNotFoundError:
                self._publish({}, recovery_pending=False)
                return EffortLoadResult("missing")
            except OSError:
                return self._corrupt()
            try:
                preferences = _parse(content)
            except (UnicodeDecodeError, _tomllib.TOMLDecodeError, EffortStoreError, TypeError, ValueError):
                return self._corrupt()
            self._publish(preferences, recovery_pending=False)
            return EffortLoadResult("valid")

    def _corrupt(self) -> EffortLoadResult:
        """Fall back to defaults, keep the bytes and flag recovery. Caller holds lock."""
        logger.warning("Model effort preferences unreadable or invalid; using defaults (file left unchanged)")
        self._publish({}, recovery_pending=True)
        return EffortLoadResult("corrupt")

    def _publish(self, preferences: dict[str, EffortIntent], *, recovery_pending: bool) -> None:
        """Swap in a new immutable map. Caller holds lock."""
        self._preferences = MappingProxyType(preferences)
        self._recovery_pending = recovery_pending

    @property
    def preferences(self) -> Mapping[str, EffortIntent]:
        """Read-only view of the published selector-to-intent map."""
        return self._preferences

    def get(self, selector: str) -> EffortIntent | None:
        """Return the saved intent for ``selector`` or ``None`` (default)."""
        return self._preferences.get(selector)

    def set(self, selector: str, intent: EffortIntent) -> EffortSaveResult:
        """Deliberately persist ``intent`` for ``selector``, then publish it.

        Storage validity does not imply the provider accepts the option;
        callers validate against the current model first. Raises
        ``EffortStoreError`` (``invalid_model``/``invalid_effort`` before any
        I/O, ``write_failed`` with prior bytes and memory unchanged).
        """
        if not isinstance(intent, (NamedEffort, ToggleEffort)):
            raise EffortStoreError("invalid_effort")
        key = _selector(selector)
        with self._lock:
            updated = dict(self._preferences)
            updated[key] = intent
            return self._commit(updated)

    def clear(self, selector: str) -> EffortSaveResult:
        """Deliberately return ``selector`` to default by durably deleting its key."""
        key = _selector(selector)
        with self._lock:
            updated = dict(self._preferences)
            updated.pop(key, None)
            return self._commit(updated)

    def _commit(self, updated: dict[str, EffortIntent]) -> EffortSaveResult:
        """Atomically write the whole map, then publish it. Caller holds lock."""
        try:
            payload = _serialize(updated)
        except (TypeError, ValueError):
            raise EffortStoreError("write_failed") from None
        temporary: str | None = None
        try:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            fd, temporary = tempfile.mkstemp(prefix=f".{self.path.name}.", suffix=".tmp", dir=self.path.parent)
            with os.fdopen(fd, "wb") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            os.chmod(temporary, 0o600)
            os.replace(temporary, self.path)
            temporary = None
        except OSError:
            raise EffortStoreError("write_failed") from None
        finally:
            if temporary is not None:
                try:
                    os.unlink(temporary)
                except OSError:
                    pass
        status: Literal["saved", "recovered"] = "recovered" if self._recovery_pending else "saved"
        self._publish(updated, recovery_pending=False)
        return EffortSaveResult(status)
