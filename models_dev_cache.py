"""Independent versioned cache for the normalized public models.dev snapshot.

The cache file (``XDGPaths.models_dev_cache_file``) holds only a schema
version, the successful-fetch time, an optional ETag and the normalized public
catalog (agreed metadata fields plus public endpoint association strings). It
never receives provider configuration, so configured connection names, private
URLs, credentials, pricing and raw response bodies cannot be persisted. Valid
snapshots load regardless of age; missing, unreadable, oversized or invalid
files are treated as absent and left untouched. Writes are best-effort atomic
replacements that keep the prior bytes on failure.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import logging
import os
from pathlib import Path
import tempfile
from types import MappingProxyType
from typing import Any

from models_dev_schema import (
    PublicCatalog,
    PublicModelMetadata,
    PublicProvider,
    ReasoningControls,
    TokenBudget,
    valid_etag,
)

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1
MAX_CACHE_BYTES = 16 * 1024 * 1024
_TOP_KEYS = frozenset({"schema_version", "fetched_at", "etag", "providers"})
_PROVIDER_KEYS = frozenset({"api", "models"})
_CONTROL_KEYS = frozenset({"toggle", "effort_values", "budgets"})
_BUDGET_KEYS = frozenset({"min", "max"})
_RESERVED_EFFORTS = frozenset({"null", "default"})
_INT_FIELDS = ("context_tokens", "input_tokens", "output_tokens")
_MODALITY_FIELDS = ("input_modalities", "output_modalities")
_BOOL_FIELDS = ("tool_calling", "reasoning", "temperature")
_MODEL_KEYS = frozenset(
    {*_INT_FIELDS, *_MODALITY_FIELDS, *_BOOL_FIELDS, "reasoning_controls"}
)


class _InvalidCache(ValueError):
    """The cache document does not match the versioned schema."""


@dataclass(frozen=True)
class CachedSnapshot:
    """A validated public catalog with its successful-fetch time and optional ETag."""

    catalog: PublicCatalog
    fetched_at: float
    etag: str | None = None


class ModelsDevCache:
    """Best-effort file store for one normalized public snapshot."""

    def __init__(self, path: Path) -> None:
        """Bind the cache to ``path`` without touching the filesystem."""
        self.path = Path(path)

    def load(self) -> CachedSnapshot | None:
        """Return the cached snapshot regardless of age, or ``None`` when absent/invalid."""
        try:
            with self.path.open("rb") as stream:
                content = stream.read(MAX_CACHE_BYTES + 1)
        except FileNotFoundError:
            return None
        except OSError:
            logger.warning("models.dev cache ignored: %s", "unreadable cache")
            return None
        if len(content) > MAX_CACHE_BYTES:
            logger.warning("models.dev cache ignored: %s", "oversized cache")
            return None
        try:
            data = json.loads(
                content.decode("utf-8"),
                object_pairs_hook=_unique_pairs,
                parse_constant=_reject_constant,
            )
            return _snapshot_from_wire(data)
        except (UnicodeDecodeError, ValueError, TypeError, RecursionError):
            logger.warning("models.dev cache ignored: %s", "invalid cache")
            return None

    def write(self, snapshot: CachedSnapshot) -> bool:
        """Atomically replace the cache with ``snapshot``; return whether it succeeded.

        Uses a same-directory temporary file, ``fsync`` and ``os.replace``; on
        failure the prior bytes (or absence) remain and one safe warning is
        logged. The caller's in-memory snapshot stays valid either way.
        """
        try:
            payload = _encode(snapshot)
            if len(payload) > MAX_CACHE_BYTES:
                raise _InvalidCache("oversized")
            _snapshot_from_wire(json.loads(payload))  # must satisfy the loader
        except (UnicodeEncodeError, ValueError, TypeError, RecursionError):
            logger.warning("models.dev cache write failed")
            return False
        temporary: str | None = None
        try:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            fd, temporary = tempfile.mkstemp(
                prefix=f".{self.path.name}.", suffix=".tmp", dir=self.path.parent
            )
            with os.fdopen(fd, "wb") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            os.chmod(temporary, 0o600)
            os.replace(temporary, self.path)
            temporary = None
        except OSError:
            logger.warning("models.dev cache write failed")
            return False
        finally:
            if temporary is not None:
                try:
                    os.unlink(temporary)
                except OSError:
                    pass
        return True


def _encode(snapshot: CachedSnapshot) -> bytes:
    """Serialize a snapshot to the versioned wire format."""
    wire = {
        "schema_version": SCHEMA_VERSION,
        "fetched_at": snapshot.fetched_at,
        "etag": snapshot.etag,
        "providers": {
            provider_id: {
                "api": provider.api,
                "models": {
                    model_id: _model_to_wire(model)
                    for model_id, model in provider.models.items()
                },
            }
            for provider_id, provider in snapshot.catalog.providers.items()
        },
    }
    return (
        json.dumps(wire, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        + "\n"
    ).encode("utf-8")


def _model_to_wire(model: PublicModelMetadata) -> dict[str, Any]:
    """Project one model; ``None`` (unknown) is kept distinct from false/empty."""
    wire: dict[str, Any] = {
        name: getattr(model, name) for name in (*_INT_FIELDS, *_BOOL_FIELDS)
    }
    for name in _MODALITY_FIELDS:
        value = getattr(model, name)
        wire[name] = None if value is None else list(value)
    controls = model.reasoning_controls
    wire["reasoning_controls"] = (
        None
        if controls is None
        else {
            "toggle": controls.toggle,
            "effort_values": list(controls.effort_values),
            "budgets": [
                {"min": b.min_tokens, "max": b.max_tokens} for b in controls.budgets
            ],
        }
    )
    return wire


def _snapshot_from_wire(data: Any) -> CachedSnapshot:
    """Validate the whole document before admitting any of it."""
    _object(data, _TOP_KEYS)
    if (
        type(data["schema_version"]) is not int
        or data["schema_version"] != SCHEMA_VERSION
    ):
        raise _InvalidCache("schema_version")
    fetched_at = data["fetched_at"]
    if not _number(fetched_at):
        raise _InvalidCache("fetched_at")
    try:
        fetched_at = float(fetched_at)
    except OverflowError:
        raise _InvalidCache("fetched_at") from None
    etag = data["etag"]
    if etag is not None and not isinstance(etag, str):
        raise _InvalidCache("etag")  # wrong type is a schema violation
    if not valid_etag(etag):
        etag = None  # an unusable validator string never invalidates a good snapshot
    providers_wire = data["providers"]
    if not isinstance(providers_wire, dict) or not providers_wire:
        raise _InvalidCache("providers")
    providers: dict[str, PublicProvider] = {}
    for provider_id, raw in providers_wire.items():
        _object(raw, _PROVIDER_KEYS)
        api = raw["api"]
        if api is not None and not isinstance(api, str):
            raise _InvalidCache("api")
        if not isinstance(raw["models"], dict):
            raise _InvalidCache("models")
        models = {
            model_id: _model_from_wire(model)
            for model_id, model in raw["models"].items()
        }
        providers[provider_id] = PublicProvider(
            provider_id, MappingProxyType(models), api
        )
    return CachedSnapshot(PublicCatalog(MappingProxyType(providers)), fetched_at, etag)


def _model_from_wire(raw: Any) -> PublicModelMetadata:
    """Validate one model's normalized fields exactly."""
    _object(raw, _MODEL_KEYS)
    values: dict[str, Any] = {}
    for name in _INT_FIELDS:
        value = raw[name]
        if value is not None and not (type(value) is int and value > 0):
            raise _InvalidCache(name)
        values[name] = value
    for name in _BOOL_FIELDS:
        value = raw[name]
        if value is not None and type(value) is not bool:
            raise _InvalidCache(name)
        values[name] = value
    for name in _MODALITY_FIELDS:
        value = raw[name]
        values[name] = None if value is None else _strings(value)
    values["reasoning_controls"] = _controls_from_wire(raw["reasoning_controls"])
    return PublicModelMetadata(**values)


def _controls_from_wire(raw: Any) -> ReasoningControls | None:
    """Validate advertised controls; ``None`` stays unknown."""
    if raw is None:
        return None
    _object(raw, _CONTROL_KEYS)
    if type(raw["toggle"]) is not bool or not isinstance(raw["budgets"], list):
        raise _InvalidCache("reasoning_controls")
    budgets = []
    for budget in raw["budgets"]:
        _object(budget, _BUDGET_KEYS)
        low, high = budget["min"], budget["max"]
        if any(bound is not None and not _number(bound) for bound in (low, high)):
            raise _InvalidCache("budget")
        if (low is not None and low < -1) or (high is not None and high < 0):
            raise _InvalidCache("budget")
        if low is not None and high is not None and low > high:
            raise _InvalidCache("budget")
        parsed = TokenBudget(low, high)
        if parsed in budgets:
            raise _InvalidCache("budget")
        budgets.append(parsed)
    efforts = _strings(raw["effort_values"])
    if len(set(efforts)) != len(efforts) or _RESERVED_EFFORTS & set(efforts):
        raise _InvalidCache("effort_values")
    return ReasoningControls(raw["toggle"], efforts, tuple(budgets))


def _object(value: Any, keys: frozenset[str]) -> None:
    """Require a JSON object with exactly ``keys``."""
    if not isinstance(value, dict) or set(value) != keys:
        raise _InvalidCache("shape")


def _strings(value: Any) -> tuple[str, ...]:
    """Require a list of non-blank strings and return it as a tuple."""
    if not isinstance(value, list) or not all(
        isinstance(item, str) and item.strip() for item in value
    ):
        raise _InvalidCache("strings")
    return tuple(value)


def _number(value: Any) -> bool:
    """Whether ``value`` is a finite JSON number (never a bool)."""
    return type(value) is int or (
        type(value) is float and value == value and abs(value) != float("inf")
    )


def _unique_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Reject duplicate JSON object keys instead of silently keeping the last."""
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise _InvalidCache("duplicate_key")
        result[key] = value
    return result


def _reject_constant(_name: str) -> Any:
    """Reject non-standard JSON constants (``NaN``/``Infinity``)."""
    raise _InvalidCache("constant")
