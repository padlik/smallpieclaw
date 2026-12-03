"""Narrow decoder for the public models.dev catalog (``https://models.dev/api.json``).

The decoder turns an already-parsed JSON document into immutable public
metadata. It reads only the agreed fields and discards everything else
(pricing, environment names, request bodies/headers, unknown fields). It holds
no state and performs no I/O; fetching and caching belong to other modules.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
import math
from typing import Any, TypeGuard


_OPTION_KEYS = {
    "toggle": frozenset({"type"}),
    "effort": frozenset({"type", "values"}),
    "budget_tokens": frozenset({"type", "min", "max"}),
}
_RESERVED_EFFORT_VALUES = frozenset({"null", "default"})
MAX_ETAG_LENGTH = 256


def valid_etag(value: object) -> TypeGuard[str]:
    """Whether ``value`` is a usable cache validator: 1..256 printable ASCII characters.

    The single ETag policy for the network response, the cache file and the
    outbound ``If-None-Match`` header. Anything else (non-ASCII, control
    characters, empty or oversized) is discarded as "no validator".
    """
    return (
        isinstance(value, str)
        and 0 < len(value) <= MAX_ETAG_LENGTH
        and all(" " <= ch <= "~" for ch in value)
    )


class ModelsDevDecodeError(ValueError):
    """The public catalog document is unusable as a whole (refresh failure)."""


@dataclass(frozen=True)
class TokenBudget:
    """An advisory reasoning-token budget; either bound may be absent (``None``)."""

    min_tokens: int | float | None = None
    max_tokens: int | float | None = None


@dataclass(frozen=True)
class ReasoningControls:
    """Advertised caller reasoning controls; an all-empty value advertises none.

    ``toggle`` is an advertised boolean on/off control; ``effort_values`` are
    advertised named effort strings, exact and in source order; ``budgets`` are
    advisory token budgets that never become selectable settings.
    """

    toggle: bool = False
    effort_values: tuple[str, ...] = ()
    budgets: tuple[TokenBudget, ...] = ()


@dataclass(frozen=True)
class PublicModelMetadata:
    """Advisory public metadata for one exact provider/model key; ``None`` is unknown."""

    context_tokens: int | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    input_modalities: tuple[str, ...] | None = None
    output_modalities: tuple[str, ...] | None = None
    tool_calling: bool | None = None
    reasoning: bool | None = None
    temperature: bool | None = None
    reasoning_controls: ReasoningControls | None = None


@dataclass(frozen=True)
class PublicProvider:
    """One public catalog provider keyed by its explicit models.dev provider key.

    ``api`` is the public endpoint association string, never an inference destination.
    """

    provider_id: str
    models: Mapping[str, PublicModelMetadata]
    api: str | None = None


@dataclass(frozen=True)
class PublicCatalog:
    """An immutable decoded public catalog keyed by explicit provider keys."""

    providers: Mapping[str, PublicProvider]


def decode_catalog(document: Any) -> PublicCatalog:
    """Decode a parsed ``api.json`` document into an immutable public catalog."""
    if not isinstance(document, dict):
        raise ModelsDevDecodeError("models.dev catalog is not a JSON object")
    if not document:
        raise ModelsDevDecodeError("models.dev catalog is empty")
    providers: dict[str, PublicProvider] = {}
    for provider_id, raw_provider in document.items():
        if not isinstance(raw_provider, dict) or not isinstance(raw_provider.get("models"), dict):
            continue
        models = {
            model_id: _decode_model(raw) for model_id, raw in raw_provider["models"].items() if isinstance(raw, dict)
        }
        api = raw_provider.get("api")
        providers[provider_id] = PublicProvider(provider_id, MappingProxyType(models), api if _nonblank(api) else None)
    if not providers:
        raise ModelsDevDecodeError("models.dev catalog has no valid provider")
    return PublicCatalog(MappingProxyType(providers))


def _decode_model(raw: dict[str, Any]) -> PublicModelMetadata:
    """Decode one model's known fields; each invalid field independently stays unknown."""
    limit = raw.get("limit")
    limit = limit if isinstance(limit, dict) else {}
    reasoning = _boolean(raw.get("reasoning"))
    controls = _reasoning_controls(raw.get("reasoning_options"))
    if reasoning is False:
        controls = ReasoningControls()
    modalities = raw.get("modalities")
    modalities = modalities if isinstance(modalities, dict) else {}
    return PublicModelMetadata(
        context_tokens=_positive_int(limit.get("context")),
        input_tokens=_positive_int(limit.get("input")),
        output_tokens=_positive_int(limit.get("output")),
        input_modalities=_modalities(modalities.get("input")),
        output_modalities=_modalities(modalities.get("output")),
        tool_calling=_boolean(raw.get("tool_call")),
        reasoning=reasoning,
        temperature=_boolean(raw.get("temperature")),
        reasoning_controls=controls,
    )


def _positive_int(value: Any) -> int | None:
    """Return a positive integer (never a bool or float), otherwise unknown."""
    return value if type(value) is int and value > 0 else None


def _modalities(value: Any) -> tuple[str, ...] | None:
    """Return a list of non-blank strings as an immutable tuple, otherwise unknown."""
    if not isinstance(value, list) or not all(_nonblank(item) for item in value):
        return None
    return tuple(value)


def _nonblank(value: Any) -> bool:
    """Whether ``value`` is a string that is not empty or whitespace-only."""
    return isinstance(value, str) and bool(value.strip())


def _boolean(value: Any) -> bool | None:
    """Return a JSON boolean unchanged, otherwise unknown."""
    return value if type(value) is bool else None


def _reasoning_controls(value: Any) -> ReasoningControls | None:
    """Decode additive ``reasoning_options``; a non-array is unknown."""
    if not isinstance(value, list):
        return None
    toggle = False
    effort_values: list[str] = []
    budgets: list[TokenBudget] = []
    for option in value:
        kind = _option_kind(option)
        if kind == "toggle":
            toggle = True
        elif kind == "effort" and isinstance(option.get("values"), list):
            for item in option["values"]:
                if _named_effort(item) and item not in effort_values:
                    effort_values.append(item)
        elif kind == "budget_tokens":
            budget = _budget(option)
            if budget is not None and budget not in budgets:
                budgets.append(budget)
    return ReasoningControls(toggle=toggle, effort_values=tuple(effort_values), budgets=tuple(budgets))


def _named_effort(value: Any) -> bool:
    """Whether an effort entry is a selectable name (not a null/default sentinel)."""
    return _nonblank(value) and value not in _RESERVED_EFFORT_VALUES


def _budget(option: dict[str, Any]) -> TokenBudget | None:
    """Validate optional finite bounds (min >= -1, max >= 0, min <= max)."""
    low = option.get("min")
    high = option.get("max")
    if "min" in option and not _bound_at_least(low, -1):
        return None
    if "max" in option and not _bound_at_least(high, 0):
        return None
    if low is not None and high is not None and low > high:
        return None
    return TokenBudget(low, high)


def _bound_at_least(value: Any, minimum: int) -> bool:
    """Whether a budget bound is a finite JSON number no lower than ``minimum``."""
    return _finite_number(value) and value >= minimum


def _finite_number(value: Any) -> bool:
    """Whether ``value`` is a finite JSON number (never a bool)."""
    return type(value) is int or (type(value) is float and math.isfinite(value))


def _option_kind(option: Any) -> str | None:
    """Return a known option type whose object carries only documented keys."""
    if not isinstance(option, dict):
        return None
    kind = option.get("type")
    allowed = _OPTION_KEYS.get(kind) if isinstance(kind, str) else None
    if allowed is None or not set(option) <= allowed:
        return None
    return kind
