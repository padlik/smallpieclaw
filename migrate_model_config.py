"""Standalone, stdout-only suggestion helper for pre-catalog model configuration.

Usage: ``python migrate_model_config.py`` (no arguments). It reads ``config.toml``
in the current directory and prints a suggested current-shape TOML document with
warning comments to stdout. It never writes files, resolves credentials, touches
the network or imports daemon/scheduler code (ADR-0050). The suggestion contains
the original credentials/references, so treat stdout as sensitive.
"""

from __future__ import annotations

import io
import math
import os
import sys
from dataclasses import dataclass
from datetime import date, datetime, time
from pathlib import Path
from typing import Any

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python < 3.11
    import tomli as tomllib  # type: ignore[no-redef]

CONFIG_NAME = "config.toml"
ADAPTERS = ("openai", "openrouter", "anthropic", "google", "ollama")

USAGE = (
    "usage: python migrate_model_config.py\n"
    "Takes no arguments: reads ./config.toml and prints suggested TOML to stdout.\n"
)


class MigrationError(Exception):
    """A failure with a fixed, value-free message that is safe to print."""


# ---------------------------------------------------------------------------
# Shape classification
# ---------------------------------------------------------------------------


def _shape_error(what: str) -> MigrationError:
    return MigrationError(f"unsupported configuration shape: {what}")


def _classify(doc: dict[str, Any]) -> str:
    """Return ``"legacy"`` or ``"current"``; raise for unsupported shapes."""
    providers = doc.get("providers")
    if providers is not None and not isinstance(providers, dict):
        raise _shape_error("[providers] must be a table")
    if "models" not in doc:
        if "llm" in doc and not providers:
            raise _shape_error("[llm]-only configuration is not supported")
        for entry in (providers or {}).values():
            if not isinstance(entry, dict) or "type" not in entry:
                raise _shape_error("provider tables without [[models]] must be typed connections")
        return "current"
    for name, entry in (providers or {}).items():
        if not isinstance(entry, dict):
            raise _shape_error("each [providers.<name>] must be a table")
        if "type" in entry:
            raise _shape_error("[[models]] cannot be mixed with typed provider connections")
        if name not in ADAPTERS:
            raise _shape_error("legacy provider tables must be named for a supported adapter")
    return "legacy"


GOOGLE_URL = "https://generativelanguage.googleapis.com/v1beta"
ANTHROPIC_URL = "https://api.anthropic.com/v1"
OLLAMA_LOCAL_URL = "http://localhost:11434"
HARDCODED_CHAT_URLS = {"google": GOOGLE_URL, "anthropic": ANTHROPIC_URL}
DEFAULT_TIMEOUT = 120

Path_ = tuple[str, ...]


class _Notes:
    """Static warning comments: document-wide and per-section (deduplicated)."""

    def __init__(self) -> None:
        self.document: list[str] = []
        self.sections: dict[Path_, list[str]] = {}

    def doc(self, message: str) -> None:
        if message not in self.document:
            self.document.append(message)

    def at(self, path: Path_, message: str) -> None:
        lines = self.sections.setdefault(path, [])
        if message not in lines:
            lines.append(message)


@dataclass(frozen=True)
class _Model:
    """A legacy ``[[models]]`` entry with provider-default inheritance applied."""

    adapter: str
    model: str
    name: str
    aliases: tuple[str, ...]
    api_key: str
    base_url: str
    timeout: int
    max_retries: int | float
    retry_delay: int | float


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _check_fields(entry: dict[str, Any], what: str) -> None:
    for key in ("api_key", "base_url"):
        if key in entry and not isinstance(entry[key], str):
            raise _shape_error(f"{what} {key} must be a string")
    if "request_timeout" in entry and not _is_int(entry["request_timeout"]):
        raise _shape_error(f"{what} request_timeout must be an integer")
    if "max_retries" in entry and not _is_int(entry["max_retries"]):
        raise _shape_error(f"{what} max_retries must be an integer")
    if "retry_delay" in entry and not _is_number(entry["retry_delay"]):
        raise _shape_error(f"{what} retry_delay must be a number")


def _legacy_models(doc: dict[str, Any]) -> list[_Model]:
    """Validate ``[[models]]`` and apply the old ``_normalize_models`` inheritance."""
    raw_models = doc["models"]
    if not isinstance(raw_models, list) or not raw_models:
        raise _shape_error("models must be a nonempty array of tables")
    tables: dict[str, Any] = doc.get("providers") or {}
    for table in tables.values():
        _check_fields(table, "provider")
    result: list[_Model] = []
    for entry in raw_models:
        if not isinstance(entry, dict):
            raise _shape_error("models must be a nonempty array of tables")
        adapter = entry.get("provider")
        if adapter not in ADAPTERS:
            raise _shape_error("each model needs a supported provider adapter")
        if not isinstance(entry.get("model"), str) or not entry["model"]:
            raise _shape_error("each model needs a nonempty model identifier")
        _check_fields(entry, "model")
        aliases = entry.get("aliases", [])
        if not isinstance(aliases, list) or not all(isinstance(a, str) for a in aliases):
            raise _shape_error("model aliases must be an array of strings")
        if not isinstance(entry.get("name", ""), str):
            raise _shape_error("model name must be a string")
        prov = tables.get(adapter)

        def inherited(key: str, default: Any, entry: dict[str, Any] = entry, prov: Any = prov) -> Any:
            if key in entry:
                return entry[key]
            if prov is not None and key in prov:
                return prov[key]
            return default

        def fill_if_nonempty(key: str, entry: dict[str, Any] = entry, prov: Any = prov) -> str:
            if key in entry:
                return entry[key]
            if prov is not None and prov.get(key):
                return prov[key]
            return ""

        result.append(
            _Model(
                adapter=adapter,
                model=entry["model"],
                name=entry.get("name", ""),
                aliases=tuple(aliases),
                api_key=fill_if_nonempty("api_key"),
                base_url=fill_if_nonempty("base_url"),
                timeout=inherited("request_timeout", DEFAULT_TIMEOUT),
                max_retries=inherited("max_retries", 5),
                retry_delay=inherited("retry_delay", 2),
            )
        )
    return result


# ---------------------------------------------------------------------------
# Connections
# ---------------------------------------------------------------------------

_ENDPOINT_NOTES = {
    "replaced": "{path} replaces a legacy base_url that the old client ignored with its historical endpoint.",
    "missing": "{path} is empty: no endpoint was configured; set it before use.",
    "local": (
        "{path} defaulted to the old local Ollama endpoint http://localhost:11434; "
        "current Ollama connections support only the cloud endpoint https://ollama.com, "
        "so review this setting."
    ),
}


def _chat_endpoint(adapter: str, raw_url: str) -> tuple[str, str]:
    """Return ``(final endpoint, note kind)`` using the old chat-client rules."""
    fixed = HARDCODED_CHAT_URLS.get(adapter)
    if fixed is not None:
        return fixed, ("replaced" if raw_url and raw_url != fixed else "")
    if raw_url:
        return raw_url, ""
    if adapter == "ollama":
        return OLLAMA_LOCAL_URL, "local"
    return "", "missing"


def _build_connections(
    models: list[_Model], doc: dict[str, Any], notes: _Notes
) -> dict[str, dict[str, Any]]:
    """Group effective legacy accounts into deterministic ``[providers.<id>]`` tables."""
    connections: dict[str, dict[str, Any]] = {}
    seen: dict[tuple[str, str, str, int], str] = {}
    counts: dict[str, int] = {}

    def add(adapter: str, api_key: str, raw_url: str, timeout: int) -> bool:
        url, kind = _chat_endpoint(adapter, raw_url)
        identity = (adapter, api_key, url, timeout)
        created = identity not in seen
        if created:
            counts[adapter] = counts.get(adapter, 0) + 1
            suffix = "" if counts[adapter] == 1 else f"-{counts[adapter]}"
            seen[identity] = f"{adapter}{suffix}"
            connections[seen[identity]] = {
                "type": adapter,
                "api_key": api_key,
                "base_url": url,
                "request_timeout": timeout,
            }
        if kind:
            conn_id = seen[identity]
            notes.at(("providers", conn_id), _ENDPOINT_NOTES[kind].format(path=f"providers.{conn_id}.base_url"))
        return created

    for model in models:
        add(model.adapter, model.api_key, model.base_url, model.timeout)
    for name, table in (doc.get("providers") or {}).items():
        api_key, raw_url = table.get("api_key", ""), table.get("base_url", "")
        timeout = table.get("request_timeout", DEFAULT_TIMEOUT)
        if add(name, api_key, raw_url, timeout) and not api_key and not raw_url:
            conn_id = seen[(name, api_key, _chat_endpoint(name, raw_url)[0], timeout)]
            notes.at(
                ("providers", conn_id),
                f"providers.{conn_id} preserves a legacy provider-default account with no credential "
                "or endpoint; remove this generated connection if unused, otherwise configure it "
                "before use.",
            )
    return connections


# ---------------------------------------------------------------------------
# Auxiliary services
# ---------------------------------------------------------------------------


def _agent_table(doc: dict[str, Any]) -> dict[str, Any]:
    agent = doc.get("agent", {})
    if not isinstance(agent, dict):
        raise _shape_error("[agent] must be a table")
    return agent


def _is_reference(value: str) -> bool:
    """True for ``env:``/``sec:``/``${...}`` values whose real text is unknown here."""
    return value.startswith(("env:", "sec:")) or "${" in value


def _active_model(models: list[_Model], agent: dict[str, Any], notes: _Notes) -> _Model | None:
    """Old main-client choice: exact upstream-ID match of ``default_model``, else first.

    A reference-dependent default, or a reference-named model scanned before a literal
    match, cannot be decided without resolving references, so no target is invented.
    """
    default = agent.get("default_model", "")
    if not isinstance(default, str):
        raise _shape_error("agent.default_model must be a string")
    if not default:
        return models[0]
    if not _is_reference(default):
        for model in models:
            if _is_reference(model.model):
                break
            if model.model == default:
                return model
    notes.doc(
        "agent.default_model could not be matched to a model identifier (references are not "
        "resolved); settings derived from the old main model could not be recovered."
    )
    return None


def _string_field(section: dict[str, Any], key: str, what: str) -> str:
    value = section.get(key, "")
    if not isinstance(value, str):
        raise _shape_error(f"{what}.{key} must be a string")
    return value


def _embeddings(
    doc: dict[str, Any], active: _Model | None, notes: _Notes
) -> dict[str, Any]:
    """Make embeddings explicit using the old raw-runtime precedence."""
    path: Path_ = ("embeddings",)
    section = doc.get("embeddings")
    if section is not None and not isinstance(section, dict):
        raise _shape_error("[embeddings] must be a table")
    tables: dict[str, Any] = doc.get("providers") or {}
    extra: dict[str, Any] = {}
    if section is None:
        if active is None:
            notes.at(
                path,
                "embeddings.provider, embeddings.base_url, embeddings.api_key and "
                "embeddings.model could not be recovered because the old main model is "
                "unknown; set them explicitly.",
            )
            return {"provider": "", "base_url": "", "api_key": "", "model": ""}
        provider_raw, api_key, base_url, model = active.adapter, active.api_key, active.base_url, active.model
        notes.at(
            path,
            "embeddings was copied from the old main model; confirm that model supports embeddings.",
        )
    else:
        provider_raw = _string_field(section, "provider", "embeddings") if "provider" in section else "openai"
        if provider_raw and not _is_reference(provider_raw) and provider_raw not in ADAPTERS:
            raise _shape_error("embeddings.provider must be a supported adapter")
        table = tables.get(provider_raw)
        api_key = _string_field(section, "api_key", "embeddings")
        if "api_key" not in section and table is not None and table.get("api_key"):
            api_key = table["api_key"]
        base_url = _string_field(section, "base_url", "embeddings")
        if "base_url" not in section and table is not None and table.get("base_url"):
            base_url = table["base_url"]
        model = _string_field(section, "model", "embeddings")
        extra = {k: v for k, v in section.items() if k not in ("provider", "api_key", "base_url", "model")}
    if not api_key and active is not None:
        api_key = active.api_key
    if not api_key:
        notes.at(
            path,
            "embeddings.api_key is empty: no credential was configured or recoverable; "
            "set it if the endpoint requires one.",
        )
    if not base_url and provider_raw != "google":
        if active is not None:
            base_url = active.base_url
    provider = provider_raw
    if _is_reference(provider_raw):
        notes.at(
            path,
            "embeddings.provider depends on a reference that is not resolved here; its adapter, "
            "endpoint rules and compatibility could not be determined, so review this section.",
        )
    elif provider_raw == "google":
        if base_url and base_url != GOOGLE_URL:
            notes.at(path, "embeddings.base_url replaces a legacy base_url that the old client ignored.")
        base_url = GOOGLE_URL
    elif provider_raw not in ("openai", "openrouter"):
        provider = "openai"
        notes.at(
            path,
            "embeddings.provider: the old runtime tried an OpenAI-compatible endpoint for this "
            "adapter; review compatibility of the recovered endpoint, key and model.",
        )
    if not base_url and provider_raw != "google":
        notes.at(path, "embeddings.base_url is empty: no endpoint was configured or recoverable; set it before use.")
    if not model:
        notes.at(path, "embeddings.model is empty: choose an embedding model; none was configured.")
    return {"provider": provider, "base_url": base_url, "api_key": api_key, "model": model, **extra}


_EXTRACTION_KEYS = ("extraction_provider", "extraction_base_url", "extraction_api_key", "extraction_model")


def _resolve_model_id(selector: str, models: list[_Model]) -> str:
    """Old ``resolve_model_id``: exact upstream ID, then name, then alias (case-insensitive).

    Returns ``""`` when unmatched or when a reference-dependent selector/identifier/name/alias
    makes the result undecidable without resolving references.
    """
    if not selector or _is_reference(selector):
        return ""
    lowered = selector.lower()
    for model in models:
        if _is_reference(model.model):
            return ""
        if model.model == selector:
            return selector
    for model in models:
        if _is_reference(model.name):
            return ""
        if model.name.lower() == lowered:
            return model.model
    for model in models:
        for alias in model.aliases:
            if _is_reference(alias):
                return ""
            if alias.lower() == lowered:
                return model.model
    return ""


def _graph(doc: dict[str, Any], models: list[_Model], notes: _Notes) -> dict[str, Any]:
    """Make graph extraction explicit using the old graph-construction fallbacks."""
    path: Path_ = ("graph_memory",)
    section = doc.get("graph_memory", {})
    if not isinstance(section, dict):
        raise _shape_error("[graph_memory] must be a table")
    default = _string_field(_agent_table(doc), "default_model", "agent")
    supplied = _string_field(section, "extraction_model", "graph_memory")
    selector = supplied or default
    selector_field = "graph_memory.extraction_model" if supplied else "agent.default_model"
    model_id = _resolve_model_id(selector, models)
    if selector and not model_id:
        notes.at(
            path,
            f"{selector_field} did not match any model identifier, name or alias; "
            "the old fallback (default model, then first model) was used, so review the "
            "extraction settings.",
        )
    model_id = model_id or _resolve_model_id(default, models)
    chosen = next((m for m in models if m.model == model_id), models[0])
    url, kind = _chat_endpoint(chosen.adapter, chosen.base_url)
    if kind:
        notes.at(path, _ENDPOINT_NOTES[kind].format(path="graph_memory.extraction_base_url"))
    if not chosen.api_key:
        notes.at(
            path,
            "graph_memory.extraction_api_key is empty: no credential was configured or "
            "recoverable; set it if the endpoint requires one.",
        )
    result = {k: v for k, v in section.items() if k not in _EXTRACTION_KEYS}
    result.update(
        extraction_provider=chosen.adapter,
        extraction_base_url=url,
        extraction_api_key=chosen.api_key,
        extraction_model=chosen.model,
    )
    return result


_REMOVED_AGENT_NOTES = {
    "default_model": "agent.default_model was removed; select the active model with /models.",
    "background_model": "agent.background_model was removed; select models with /models.",
    "fallback_model": "agent.fallback_model was removed; fallback models no longer exist.",
    "fallback_models": "agent.fallback_models was removed; fallback models no longer exist.",
    "ctx_max_tokens": (
        "agent.ctx_max_tokens was removed and is not converted: its meaning differs from "
        "agent.compaction_threshold_tokens (estimated input tokens before compaction, default 60000); "
        "set that field if you need another value."
    ),
    "diagnose_empty_responses": (
        "agent.diagnose_empty_responses was removed; empty-response diagnostics no longer exist."
    ),
}


def _agent(
    doc: dict[str, Any], models: list[_Model], active: _Model | None, notes: _Notes
) -> dict[str, Any] | None:
    """Drop obsolete agent keys and make retry policy explicit (now agent-wide)."""
    path: Path_ = ("agent",)
    agent = _agent_table(doc)
    result = {k: v for k, v in agent.items() if k not in _REMOVED_AGENT_NOTES}
    for key in ("max_retries", "retry_delay"):
        if key in result:
            continue
        if active is not None:
            result[key] = getattr(active, key)
            notes.at(
                path,
                "agent.max_retries and agent.retry_delay are now agent-wide; missing values were "
                "copied from the old main model's effective settings.",
            )
        else:
            notes.at(
                path,
                "agent.max_retries and agent.retry_delay were not inferred because the old main "
                "model is unknown; set them if needed.",
            )
    if len({(m.max_retries, m.retry_delay) for m in models}) > 1:
        notes.at(
            path,
            "legacy models had differing retry policies; they cannot all be preserved as one "
            "agent-wide policy.",
        )
    if not result and "agent" not in doc:
        return None
    return result


def _llm_error_handling(doc: dict[str, Any]) -> dict[str, Any] | None:
    section = doc.get("llm_error_handling")
    if not isinstance(section, dict) or "retry_timeout_seconds" not in section:
        return None
    return {k: v for k, v in section.items() if k != "retry_timeout_seconds"}


# ---------------------------------------------------------------------------
# Transformation
# ---------------------------------------------------------------------------


def _transform(doc: dict[str, Any]) -> tuple[dict[str, Any], _Notes]:
    notes = _Notes()
    if _classify(doc) == "current":
        return doc, notes
    models = _legacy_models(doc)
    agent = _agent_table(doc)
    active = _active_model(models, agent, notes)
    replacements: dict[str, Any] = {
        "providers": _build_connections(models, doc, notes),
        "embeddings": _embeddings(doc, active, notes),
        "graph_memory": _graph(doc, models, notes),
    }
    for key, section in (
        ("agent", _agent(doc, models, active, notes)),
        ("llm_error_handling", _llm_error_handling(doc)),
    ):
        if section is not None:
            replacements[key] = section
    out: dict[str, Any] = {}
    for key, value in doc.items():
        if key == "models":
            if "providers" not in doc:
                out["providers"] = replacements.pop("providers")
        elif key in replacements:
            out[key] = replacements.pop(key)
        else:
            out[key] = value
    out.update(replacements)
    return out, notes


# ---------------------------------------------------------------------------
# Source spans: a small TOML lexer that only locates statements
# ---------------------------------------------------------------------------

_BARE_CHARS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-")
_SCALAR_CHARS = _BARE_CHARS | frozenset("+.:")
_MAPPING_ERROR = "could not map config.toml source text for editing"


@dataclass(frozen=True)
class _Stmt:
    """One TOML statement: its kind, key parts and exact source span.

    ``start`` is the start of the statement's first line and ``end`` is just past
    its terminating newline (or the end of text). ``exempt`` holds the line-start
    offsets of standalone comment lines inside a multiline array or inline table.
    """

    kind: str
    key: tuple[str, ...]
    start: int
    end: int
    exempt: frozenset[int]


class _Lexer:
    """Locate statements in already-validated TOML without rebuilding any text."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.size = len(text)

    def fail(self) -> MigrationError:
        return MigrationError(_MAPPING_ERROR)

    def char(self, i: int) -> str:
        return self.text[i] if i < self.size else ""

    def line_start(self, i: int) -> int:
        return self.text.rfind("\n", 0, i) + 1

    def eol(self, i: int) -> int:
        j = self.text.find("\n", i)
        if j < 0:
            return self.size
        return j - 1 if j > i and self.text[j - 1] == "\r" else j

    def skip_ws(self, i: int) -> int:
        while self.char(i) in (" ", "\t") and i < self.size:
            i += 1
        return i

    def skip_blank(self, i: int, exempt: set[int]) -> int:
        """Skip whitespace, newlines and comments inside arrays/inline tables."""
        while i < self.size:
            c = self.text[i]
            if c in " \t\n":
                i += 1
            elif c == "\r" and self.char(i + 1) == "\n":
                i += 2
            elif c == "#":
                start = self.line_start(i)
                if not self.text[start:i].strip(" \t"):
                    exempt.add(start)
                i = self.eol(i)
            else:
                break
        return i

    def basic_end(self, i: int) -> int:
        j = i + 1
        while j < self.size:
            c = self.text[j]
            if c == "\\":
                j += 2
            elif c == '"':
                return j + 1
            elif c == "\n":
                break
            else:
                j += 1
        raise self.fail()

    def multiline_end(self, i: int, quote: str) -> int:
        delimiter = quote * 3
        j = i + 3
        while j < self.size:
            if quote == '"' and self.text[j] == "\\":
                j += 2
                continue
            if self.text.startswith(delimiter, j):
                k = j + 3
                extra = 0
                while extra < 2 and self.char(k) == quote:
                    k += 1
                    extra += 1
                return k
            j += 1
        raise self.fail()

    def key(self, i: int) -> tuple[tuple[str, ...], int]:
        parts: list[str] = []
        while True:
            i = self.skip_ws(i)
            c = self.char(i)
            if c == '"':
                j = self.basic_end(i)
                try:
                    parts.append(tomllib.loads("k = " + self.text[i:j])["k"])
                except (ValueError, KeyError):
                    raise self.fail() from None
            elif c == "'":
                j = self.text.find("'", i + 1)
                if j < 0:
                    raise self.fail()
                parts.append(self.text[i + 1:j])
                j += 1
            else:
                j = i
                while self.char(j) in _BARE_CHARS and j < self.size:
                    j += 1
                if j == i:
                    raise self.fail()
                parts.append(self.text[i:j])
            i = self.skip_ws(j)
            if self.char(i) != ".":
                return tuple(parts), i
            i += 1

    def value(self, i: int, exempt: set[int]) -> int:
        text = self.text
        if text.startswith('"""', i):
            return self.multiline_end(i, '"')
        if text.startswith("'''", i):
            return self.multiline_end(i, "'")
        c = self.char(i)
        if c == '"':
            return self.basic_end(i)
        if c == "'":
            j = text.find("'", i + 1)
            if j < 0:
                raise self.fail()
            return j + 1
        if c in "[{":
            closing = "]" if c == "[" else "}"
            i += 1
            while True:
                i = self.skip_blank(i, exempt)
                if self.char(i) == closing:
                    return i + 1
                if closing == "}":
                    _, i = self.key(i)
                    i = self.skip_ws(i)
                    if self.char(i) != "=":
                        raise self.fail()
                    i = self.skip_ws(i + 1)
                i = self.skip_blank(self.value(i, exempt), exempt)
                if self.char(i) == ",":
                    i += 1
                elif self.char(i) != closing:
                    raise self.fail()
        j = i
        while True:
            while self.char(j) in _SCALAR_CHARS and j < self.size:
                j += 1
            token = text[i:j]
            if (
                len(token) == 10 and token[4:5] == "-" and token[7:8] == "-"
                and self.char(j) == " " and self.char(j + 1).isdigit()
            ):
                j += 1
                continue
            break
        if j == i:
            raise self.fail()
        return j

    def statements(self) -> list[_Stmt]:
        result: list[_Stmt] = []
        i = 0
        while i < self.size:
            c = self.text[i]
            if c in " \t\n":
                i += 1
                continue
            if c == "\r" and self.char(i + 1) == "\n":
                i += 2
                continue
            if c == "#":
                i = self.eol(i)
                continue
            start = self.line_start(i)
            exempt: set[int] = set()
            if c == "[":
                kind = "aot" if self.text.startswith("[[", i) else "table"
                key, i = self.key(i + (2 if kind == "aot" else 1))
                closing = "]]" if kind == "aot" else "]"
                if not self.text.startswith(closing, i):
                    raise self.fail()
                i += len(closing)
            else:
                kind = "kv"
                key, i = self.key(i)
                if self.char(i) != "=":
                    raise self.fail()
                i = self.value(self.skip_ws(i + 1), exempt)
            i = self.skip_ws(i)
            if self.char(i) == "#":
                i = self.eol(i)
            if self.text.startswith("\r\n", i):
                i += 2
            elif self.char(i) == "\n":
                i += 1
            elif i < self.size:
                raise self.fail()
            result.append(_Stmt(kind, key, start, i, frozenset(exempt)))
        return result


def _scan(text: str) -> list[_Stmt]:
    """Return every statement of *text* with its exact source span."""
    try:
        return _Lexer(text).statements()
    except RecursionError:
        raise MigrationError(_MAPPING_ERROR) from None


@dataclass(frozen=True)
class _Owned:
    """A statement attributed to its logical TOML location.

    ``names`` is the full logical key path (header path, or table context plus the
    assignment's dotted key); ``ctx`` is the table context the statement sits in;
    ``index`` is the element index of a top-level array of tables, else -1.
    """

    stmt: _Stmt
    names: tuple[str, ...]
    ctx: tuple[str, ...]
    index: int


def _navigate(doc: dict[str, Any], names: tuple[str, ...], aot: dict[tuple[str, ...], int]) -> object:
    node: object = doc
    for depth, part in enumerate(names, start=1):
        if not isinstance(node, dict) or part not in node:
            raise MigrationError(_MAPPING_ERROR)
        node = node[part]
        prefix = names[:depth]
        if isinstance(node, list) and prefix in aot:
            if aot[prefix] >= len(node):
                raise MigrationError(_MAPPING_ERROR)
            node = node[aot[prefix]]
    return node


def _own(text: str, doc: dict[str, Any]) -> list[_Owned]:
    """Attribute every scanned statement to its logical owner, checked against *doc*."""
    result: list[_Owned] = []
    ctx: tuple[str, ...] = ()
    aot: dict[tuple[str, ...], int] = {}
    for stmt in _scan(text):
        if stmt.kind == "kv":
            names = ctx + stmt.key
        else:
            names = stmt.key
            if stmt.kind == "aot":
                aot[names] = aot.get(names, -1) + 1
                for other in [k for k in aot if len(k) > len(names) and k[: len(names)] == names]:
                    del aot[other]
            ctx = names
        _navigate(doc, names, aot)
        result.append(_Owned(stmt, names, ctx, aot.get(names[:1], -1)))
    if {o.names[0] for o in result} != set(doc):
        raise MigrationError(_MAPPING_ERROR)
    return result


# ---------------------------------------------------------------------------
# Source splicing: original text plus prefixes and insertions
# ---------------------------------------------------------------------------

NOTE_PREFIX = "# migration: "
# Phases at one offset: 0 = after the preceding statement, 1 = before the next, 2 = appended.
_AFTER, _BEFORE, _APPEND = 0, 1, 2


def _note_lines(notes: list[str]) -> list[str]:
    return [NOTE_PREFIX + note for note in notes]


class _Edits:
    """Non-overlapping edits: line prefixes plus insertions at statement boundaries."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.prefixed: set[int] = set()
        self.inserts: list[tuple[int, int, int, list[str]]] = []

    def insert(self, offset: int, phase: int, lines: list[str]) -> None:
        if lines:
            self.inserts.append((offset, phase, len(self.inserts), list(lines)))

    def disable(self, stmts: list[_Stmt], label: str, notes: list[str]) -> None:
        """Comment out complete statements inside static BEGIN/END markers."""
        self.insert(stmts[0].start, _BEFORE, [*_note_lines(notes), f"# --- BEGIN deprecated: {label} ---"])
        for stmt in stmts:
            pos = stmt.start
            while pos < stmt.end:
                nxt = self.text.find("\n", pos, stmt.end)
                nxt = stmt.end if nxt < 0 else nxt + 1
                if self.text[pos:nxt].strip(" \t\r\n") and pos not in stmt.exempt:
                    self.prefixed.add(pos)
                pos = nxt
        self.insert(stmts[-1].end, _AFTER, [f"# --- END deprecated: {label} ---"])


def _newline(text: str) -> str:
    first = text.find("\n")
    return "\r\n" if first > 0 and text[first - 1] == "\r" else "\n"


def _splice(text: str, edits: _Edits) -> str:
    """Copy *text* verbatim, adding ``# `` prefixes and inserted lines."""
    nl = _newline(text)
    by_offset: dict[int, list[str]] = {}
    for offset, _phase, _seq, lines in sorted(edits.inserts, key=lambda e: (e[0], e[1], e[2])):
        by_offset.setdefault(offset, []).extend(lines)
    out: list[str] = []
    pos = 0
    size = len(text)
    while pos < size:
        out.extend(line + nl for line in by_offset.get(pos, []))
        nxt = text.find("\n", pos)
        nxt = size if nxt < 0 else nxt + 1
        out.append(("# " if pos in edits.prefixed else "") + text[pos:nxt])
        pos = nxt
    starts = {0, size, *(i + 1 for i, c in enumerate(text) if c == "\n")}
    if not set(by_offset) <= starts:
        raise MigrationError(_MAPPING_ERROR)
    tail = by_offset.get(size, [])
    if tail:
        if text and not text.endswith("\n"):
            out.append(nl + nl.join(tail))
        else:
            out.extend(line + nl for line in tail)
    return "".join(out)


# ---------------------------------------------------------------------------
# TOML serialization (parsed-value equality only)
# ---------------------------------------------------------------------------

_SHORT_ESCAPES = {'"': '\\"', "\\": "\\\\", "\b": "\\b", "\t": "\\t", "\n": "\\n", "\f": "\\f", "\r": "\\r"}


def _string(value: str) -> str:
    out = ['"']
    for ch in value:
        code = ord(ch)
        if ch in _SHORT_ESCAPES:
            out.append(_SHORT_ESCAPES[ch])
        elif code < 0x20 or code == 0x7F:
            out.append(f"\\u{code:04x}")
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)


def _key(key: str) -> str:
    return key if key and all(c.isascii() and (c.isalnum() or c in "_-") for c in key) else _string(key)


def _inline(value: object) -> str:
    kind = type(value)
    if kind is bool:
        return "true" if value else "false"
    if kind is str:
        return _string(value)  # type: ignore[arg-type]
    if kind is int:
        return str(value)
    if kind is float:
        number: float = value  # type: ignore[assignment]
        if math.isnan(number):
            return "nan"
        if math.isinf(number):
            return "inf" if number > 0 else "-inf"
        return repr(number)
    if kind in (datetime, date, time):
        return value.isoformat()  # type: ignore[attr-defined]
    if kind is list:
        return "[" + ", ".join(_inline(v) for v in value) + "]"  # type: ignore[attr-defined]
    if kind is dict:
        pairs = ", ".join(f"{_key(k)} = {_inline(v)}" for k, v in value.items())  # type: ignore[attr-defined]
        return "{" + pairs + "}"
    raise MigrationError("could not render the suggestion")


def _same(left: object, right: object) -> bool:
    """Type-strict, NaN-aware parsed-value equality (a bool is not an int)."""
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(_same(left[k], right[k]) for k in left)  # type: ignore[attr-defined]
    if isinstance(left, list):
        return len(left) == len(right) and all(_same(x, y) for x, y in zip(left, right, strict=True))  # type: ignore[arg-type]
    if isinstance(left, float) and math.isnan(left):
        return math.isnan(right)  # type: ignore[arg-type]
    return left == right


# ---------------------------------------------------------------------------
# Edit planning: where every replacement goes in the original text
# ---------------------------------------------------------------------------

_SECTIONS = ("agent", "embeddings", "graph_memory", "llm_error_handling")
_APPENDABLE = ("agent", "embeddings", "graph_memory")
_FIELD_LABELS = frozenset(
    [f"agent.{key}" for key in _REMOVED_AGENT_NOTES]
    + ["llm_error_handling.retry_timeout_seconds"]
    + [f"embeddings.{key}" for key in ("provider", "base_url", "api_key", "model")]
    + [f"graph_memory.{key}" for key in _EXTRACTION_KEYS]
)
_BLOCK_NOTES = {
    "models": (
        "[[models]] was removed: name, provider, model, max_tokens, temperature, top_p, vision, "
        "reasoning, aliases, context_window, max_retries and retry_delay are not connection "
        "fields; connections are [providers.<id>] and models are selected with /models."
    ),
    "providers": (
        "legacy provider-default tables are disabled; the generated [providers.<id>] connections "
        "carry their connection settings."
    ),
    "llm_error_handling.retry_timeout_seconds": (
        "llm_error_handling.retry_timeout_seconds was removed; failed requests are now "
        "recovered with /resume."
    ),
    **{f"agent.{key}": message for key, message in _REMOVED_AGENT_NOTES.items()},
}


def _block_note(label: str) -> str:
    if label in _BLOCK_NOTES:
        return _BLOCK_NOTES[label]
    if label in _SECTIONS:
        return (
            f"{label} was written as an inline table; it is disabled and replaced by the "
            "completed assignment that follows."
        )
    return f"{label} was replaced by the reconstructed value that follows."


def _dotted(*parts: str) -> str:
    return ".".join(_key(part) for part in parts)


def _connection_lines(conn_id: str, conn: dict[str, Any], notes: _Notes, dotted: bool) -> list[str]:
    lines = ["", *_note_lines(notes.sections.get(("providers", conn_id), []))]
    if dotted:
        return lines + [f"{_dotted('providers', conn_id, k)} = {_inline(v)}" for k, v in conn.items()]
    return lines + [f"[{_dotted('providers', conn_id)}]"] + [f"{_key(k)} = {_inline(v)}" for k, v in conn.items()]


class _Planner:
    """Turn the intended migration into edits of the original source text."""

    def __init__(self, text: str, doc: dict[str, Any], out: dict[str, Any], notes: _Notes) -> None:
        self.text = text
        self.doc = doc
        self.out = out
        self.notes = notes
        self.owned = _own(text, doc)
        self.edits = _Edits(text)
        self.labels: dict[int, tuple[tuple[Any, ...], str]] = {}
        self.replacements: dict[str, list[str]] = {}

    # -- section analysis ------------------------------------------------------------

    def _section(self, name: str) -> list[_Owned]:
        return [o for o in self.owned if o.names[0] == name]

    def _diff(self, name: str) -> tuple[list[str], list[str]]:
        old = self.doc.get(name)
        new = self.out.get(name)
        old = old if isinstance(old, dict) else {}
        new = new if isinstance(new, dict) else {}
        changed = [k for k in old if k not in new or not _same(old[k], new[k])]
        added = [k for k in new if k not in old]
        return changed, added

    def _classify_statements(self) -> None:
        for position, o in enumerate(self.owned):
            head = o.names[0]
            if head == "models":
                self.labels[position] = (("models", o.index), "models")
            elif head == "providers":
                adapter = o.names[1] if len(o.names) > 1 else ""
                self.labels[position] = (("providers", adapter), "providers")
        for name in _SECTIONS:
            changed, added = self._diff(name)
            if not changed and not added:
                continue
            section = self._section(name)
            container = [o for o in section if o.names == (name,) and o.stmt.kind == "kv"]
            if container:
                self.labels[self.owned.index(container[0])] = ((name,), name)
                continue
            for key in changed:
                label = f"{name}.{key}"
                if label not in _FIELD_LABELS:
                    raise MigrationError(_MAPPING_ERROR)
                targets = [o for o in section if o.names[:2] == (name, key)]
                replaced = key in (self.out.get(name) or {})
                if not targets or (replaced and any(o.stmt.kind != "kv" for o in targets)):
                    raise MigrationError(_MAPPING_ERROR)
                for o in targets:
                    self.labels[self.owned.index(o)] = ((name, key), label)

    # -- planning steps -----------------------------------------------------------

    def _provider_groups(self) -> None:
        connections: dict[str, dict[str, Any]] = self.out["providers"]
        adapters: dict[str, list[str]] = {}
        for conn_id, conn in connections.items():
            adapters.setdefault(conn["type"], []).append(conn_id)
        original = self.doc.get("providers") or {}
        first_model = next(o for o in self.owned if o.names[0] == "models")
        opens_output = first_model.stmt.start == 0 and not self.notes.document
        missing: list[str] = []
        for adapter, ids in adapters.items():
            anchors = [
                o for o in self.owned
                if o.names[:2] == ("providers", adapter)
                or (o.names == ("providers",) and o.stmt.kind == "kv" and adapter in original)
            ]
            anchor = anchors[-1] if anchors else first_model
            dotted = anchor.ctx == ()
            lines = [ln for conn_id in ids for ln in _connection_lines(conn_id, connections[conn_id], self.notes, dotted)]
            if anchors:
                end = anchor.stmt.end
                if end < len(self.text) and not self.text.startswith(("\n", "\r\n"), end):
                    lines.append("")  # separate the group from the following source line
                self.after_anchor.append((end, lines))
            else:
                if opens_output and not missing:
                    lines = lines[1:]  # no generated blank line before the first output line
                missing += lines
        if missing:
            self.edits.insert(first_model.stmt.start, _BEFORE, missing + [""])

    def _section_notes(self, name: str) -> None:
        messages = _note_lines(self.notes.sections.get((name,), []))
        if not messages:
            return
        section = self._section(name)
        header = [o for o in section if o.stmt.kind == "table" and o.names == (name,)]
        if header:
            self.edits.insert(header[0].stmt.end, _AFTER, messages)
        elif section and (name in self.out and self._representation(name) != "append"):
            self.edits.insert(section[0].stmt.start, _BEFORE, messages)

    def _representation(self, name: str) -> str:
        section = self._section(name)
        if any(o.names == (name,) and o.stmt.kind == "kv" for o in section):
            return "inline"
        if any(o.names == (name,) and o.stmt.kind == "table" for o in section):
            return "header"
        if any(o.ctx == () and o.stmt.kind == "kv" for o in section):
            return "dotted"
        return "implicit" if section else "append"

    def _blocks(self) -> None:
        seen_labels: set[str] = set()
        positions = sorted(self.labels)
        run: list[int] = []
        for position in positions + [-1]:
            if run and (position != run[-1] + 1 or self.labels.get(position, (None,))[0] != self.labels[run[0]][0]):
                identity, label = self.labels[run[0]]
                notes = [] if label in seen_labels and label in ("models", "providers") else [_block_note(label)]
                if label in _SECTIONS:
                    removed = [k for k in self._diff(label)[0] if f"{label}.{k}" in _BLOCK_NOTES]
                    notes += [_BLOCK_NOTES[f"{label}.{k}"] for k in removed]
                seen_labels.add(label)
                stmts = [self.owned[p].stmt for p in run]
                self.edits.disable(stmts, label, notes)
                self._replacement(identity, self.owned[run[-1]])
                for item in [item for item in self.after_anchor if item[0] == stmts[-1].end]:
                    self.edits.insert(item[0], _AFTER, item[1])
                    self.after_anchor.remove(item)
                run = []
            if position >= 0:
                run.append(position)

    def _replacement(self, identity: tuple[Any, ...], last: _Owned) -> None:
        if identity[0] in ("models", "providers"):
            return
        name = identity[0]
        new = self.out.get(name, {})
        if len(identity) == 1:
            self.edits.insert(last.stmt.end, _AFTER, [f"{_key(name)} = {_inline(new)}"])
        elif identity[1] in new:
            self.edits.insert(last.stmt.end, _AFTER, [f"{_dotted(*last.stmt.key)} = {_inline(new[identity[1]])}"])

    def _remains_empty(self, name: str, added: list[str]) -> bool:
        """True when *name* must stay an (empty) table but no active statement would define it."""
        if name not in self.out or self.out[name] != {} or added:
            return False
        return all(self.owned.index(o) in self.labels for o in self._section(name))

    def _implicit_sections(self) -> None:
        """Define a section that only exists through sub-tables right before its first one."""
        for name in _SECTIONS:
            if self._representation(name) != "implicit":
                continue
            _, added = self._diff(name)
            if not added and not self._remains_empty(name, added):
                continue
            new = self.out[name]
            first = self._section(name)[0]
            lines = [f"[{_key(name)}]"] + [f"{_key(k)} = {_inline(new[k])}" for k in added]
            self.edits.insert(first.stmt.start, _BEFORE, lines + [""])

    def _additions(self) -> list[str]:
        appended: list[str] = []
        for name in _SECTIONS:
            _, added = self._diff(name)
            new = self.out.get(name, {})
            kind = self._representation(name)
            if kind == "dotted" and self._remains_empty(name, added):
                anchor = [o for o in self._section(name) if o.ctx == ()][-1].stmt.end
                self.edits.insert(anchor, _AFTER, [f"{_key(name)} = {{}}"])
                continue
            if not added or kind in ("inline", "implicit"):
                continue
            section = self._section(name)
            if kind == "header":
                direct = [o for o in section if o.ctx == (name,)]
                anchor = direct[-1].stmt.end
                lines = [f"{_key(k)} = {_inline(new[k])}" for k in added]
            elif kind == "dotted":
                anchor = [o for o in section if o.ctx == ()][-1].stmt.end
                lines = [f"{_dotted(name, k)} = {_inline(new[k])}" for k in added]
            else:
                if name not in _APPENDABLE:
                    raise MigrationError(_MAPPING_ERROR)
                appended += ["", *_note_lines(self.notes.sections.get((name,), [])), f"[{_key(name)}]"]
                appended += [f"{_key(k)} = {_inline(new[k])}" for k in added]
                continue
            self.edits.insert(anchor, _AFTER, lines)
        return appended

    def render(self) -> str:
        self.after_anchor: list[tuple[int, list[str]]] = []
        self.edits.insert(0, _BEFORE, _note_lines(self.notes.document))
        self._classify_statements()
        self._provider_groups()
        for name in _SECTIONS:
            if self._representation(name) != "append":
                self._section_notes(name)
        self._implicit_sections()
        self._blocks()
        if self.after_anchor:
            raise MigrationError(_MAPPING_ERROR)
        appended = self._additions()
        self.edits.insert(len(self.text), _APPEND, appended)
        return _splice(self.text, self.edits)


def _render(text: str, doc: dict[str, Any], out: dict[str, Any], notes: _Notes) -> str:
    """Edit the original *text* so that it parses to *out*, keeping every original line."""
    return _Planner(text, doc, out, notes).render()


# ---------------------------------------------------------------------------
# Entry points
# ---------------------------------------------------------------------------


def suggest(text: str) -> str:
    """Return the suggested TOML for legacy/current configuration *text*."""
    try:
        doc = tomllib.loads(text)
    except (ValueError, RecursionError):
        # TOMLDecodeError is a ValueError; oversized integers and very deep nesting also land here.
        raise MigrationError("config.toml is not valid TOML or exceeds supported limits") from None
    if _classify(doc) == "current":
        return text
    out, notes = _transform(doc)
    try:
        text_out = _render(text, doc, out, notes)
        verified = _same(tomllib.loads(text_out), out)
    except (ValueError, RecursionError):
        raise MigrationError("could not render the suggestion") from None
    if not verified:
        raise MigrationError("could not render the suggestion")
    return text_out


def _stdout_is_input() -> bool:
    """True when stdout is the input file itself (same device and inode).

    Covers a direct path, a hard link, a symlink and append redirection. It cannot
    undo a shell ``>`` truncation, which happens before this program starts.
    """
    try:
        descriptor = sys.stdout.fileno()
    except io.UnsupportedOperation:
        return False  # an in-memory stream has no descriptor and cannot alias a file
    try:
        out_stat = os.fstat(descriptor)
    except OSError:
        raise MigrationError("cannot check where stdout is written") from None
    try:
        in_stat = os.stat(CONFIG_NAME)
    except OSError:
        return False  # the read below reports a missing or unreadable input
    return os.path.samestat(out_stat, in_stat)


def main(argv: list[str] | None = None) -> int:
    """Run the helper; returns the process status (0, 1 or 2)."""
    args = sys.argv[1:] if argv is None else argv
    if args:
        sys.stderr.write(USAGE)
        return 2
    try:
        if _stdout_is_input():
            raise MigrationError(
                "refusing to write the suggestion onto ./config.toml; redirect stdout to a "
                "separate file such as config.new.toml"
            )
        try:
            text = Path(CONFIG_NAME).read_bytes().decode("utf-8")
        except (OSError, UnicodeDecodeError):
            raise MigrationError("cannot read ./config.toml as UTF-8 text") from None
        output = suggest(text)
    except MigrationError as exc:
        sys.stderr.write(f"migrate_model_config: {exc}\n")
        return 1
    sys.stdout.buffer.write(output.encode("utf-8"))
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
