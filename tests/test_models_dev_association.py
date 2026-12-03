"""Tests for exact models.dev catalog association and exact model lookup."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from models_dev_association import lookup_model, resolve_catalog_provider
from models_dev_schema import PublicCatalog, decode_catalog


def _catalog(**providers: dict[str, Any]) -> PublicCatalog:
    """Build a decoded catalog from provider-keyed raw entries."""
    return decode_catalog(providers)


def _provider(api: str | None = None, *models: str) -> dict[str, Any]:
    """Return one raw provider entry with optional ``api`` and named models."""
    entry: dict[str, Any] = {"models": {model: {"tool_call": True} for model in models}}
    if api is not None:
        entry["api"] = api
    return entry


OFFICIAL = _catalog(
    openai=_provider(None, "gpt-x"),
    anthropic=_provider(None, "claude-x"),
    google=_provider(None, "gemini-x"),
    **{"ollama-cloud": _provider(None, "deepseek-v4.1-flash")},
)


def _resolved_id(catalog: PublicCatalog, adapter: str, base_url: str | None, override: str | None = None) -> str | None:
    """Return the resolved provider ID or ``None``."""
    provider = resolve_catalog_provider(catalog, adapter, base_url, override)
    return provider.provider_id if provider is not None else None


def test_default_openai_endpoint_resolves_official_catalog() -> None:
    """An omitted base_url uses the adapter's effective official endpoint."""
    assert _resolved_id(OFFICIAL, "openai", None) == "openai"


_OFFICIAL_TABLE = [
    ("api.openai.com", ("", "/v1"), "openai"),
    ("api.anthropic.com", ("", "/v1"), "anthropic"),
    ("generativelanguage.googleapis.com", ("", "/v1beta", "/v1beta/openai"), "google"),
    ("ollama.com", ("", "/api", "/v1"), "ollama-cloud"),
]
_OFFICIAL_CASES = [
    (f"https://{host}{port}{root}{slash}", catalog_id)
    for host, roots, catalog_id in _OFFICIAL_TABLE
    for root in roots
    for port in ("", ":443")
    for slash in ("", "/")
]


@pytest.mark.parametrize(("base_url", "catalog_id"), _OFFICIAL_CASES)
def test_complete_official_table_with_default_port_and_trailing_slash(base_url: str, catalog_id: str) -> None:
    """Every listed host/root resolves with implicit or explicit 443 and optional slash."""
    assert _resolved_id(OFFICIAL, "openai", base_url) == catalog_id


@pytest.mark.parametrize("adapter", ["anthropic", "google", "ollama"])
def test_default_endpoints_of_other_adapters_resolve(adapter: str) -> None:
    """Omitted base_url uses each adapter's real effective endpoint."""
    expected = {"anthropic": "anthropic", "google": "google", "ollama": "ollama-cloud"}[adapter]
    assert _resolved_id(OFFICIAL, adapter, None) == expected


def test_scheme_and_host_case_are_normalized() -> None:
    """Scheme and host case do not matter; path case does."""
    assert _resolved_id(OFFICIAL, "openai", "HTTPS://API.OpenAI.COM/v1") == "openai"
    assert _resolved_id(OFFICIAL, "openai", "https://api.openai.com/V1") is None


@pytest.mark.parametrize(
    "base_url",
    [
        "http://api.openai.com/v1",
        "https://api.openai.com:8443/v1",
        "https://api.openai.com/v1/extra",
        "https://api.openai.com/v2",
        "https://api.openai.com//v1",
        "https://api.openai.com/v1//",
        "https://ollama.com/api/v1",
        "https://evil-api.openai.com/v1",
        "https://api.openai.com.evil.example/v1",
        "https://proxy.example/api.openai.com/v1",
        "https://user@api.openai.com/v1",
        "https://user:pw@api.openai.com/v1",
        "https://api.openai.com/v1?x=1",
        "https://api.openai.com/v1?",
        "https://api.openai.com/v1#frag",
        "https://api.openai.com/v1#",
        "https://api.openai.com.:443/v1",
        "https://api.openai.com:/v1",
        "https://api.openai.com:99999/v1",
        "https://api.openai.com/{version}",
        "https://${HOST}/v1",
        " https://api.openai.com/v1",
        "https://api.openai.com/v1 ",
        "https://api.openai.com\\@evil.example/v1",
        "//api.openai.com/v1",
        "api.openai.com/v1",
    ],
)
def test_spoofed_or_unsafe_endpoints_do_not_associate(base_url: str) -> None:
    """Insecure, lookalike, wrong-root, userinfo, query, fragment and template URLs never match."""
    assert _resolved_id(OFFICIAL, "openai", base_url) is None


def test_custom_proxy_override_selects_exact_catalog_entry() -> None:
    """An explicit override wins over the private proxy URL and official recognition."""
    catalog = _catalog(deepseek=_provider("https://api.deepseek.com", "deepseek-chat"), openai=_provider(None, "gpt-x"))
    assert _resolved_id(catalog, "openai", "https://proxy.internal:8080/v1", "deepseek") == "deepseek"
    assert _resolved_id(catalog, "openai", "https://api.openai.com/v1", "deepseek") == "deepseek"


@pytest.mark.parametrize("override", ["unknown", "OpenAI", " openai", "openai "])
def test_override_absent_from_catalog_never_falls_back(override: str) -> None:
    """An unknown or non-exact override yields no provider even when the URL would match."""
    assert _resolved_id(OFFICIAL, "openai", "https://api.openai.com/v1", override) is None


def test_unique_exact_public_api_url_associates() -> None:
    """A non-official endpoint matching exactly one public ``api`` (after normalization) resolves."""
    catalog = _catalog(deepseek=_provider("https://API.DeepSeek.com/v1/", "deepseek-chat"), other=_provider(None, "x"))
    assert _resolved_id(catalog, "openai", "https://api.deepseek.com:443/v1") == "deepseek"


def test_ambiguous_public_api_url_does_not_associate() -> None:
    """Two providers sharing an endpoint never resolve to the first one."""
    catalog = _catalog(a=_provider("https://gw.example/v1", "m"), b=_provider("https://gw.example/v1/", "m"))
    assert _resolved_id(catalog, "openai", "https://gw.example/v1") is None


@pytest.mark.parametrize(
    ("configured", "public"),
    [
        ("https://api.deepseek.com/v1", "https://api.deepseek.com"),
        ("https://api.deepseek.com", "https://api.deepseek.com/v1"),
        ("https://api.deepseek.com:8443/v1", "https://api.deepseek.com/v1"),
        ("https://eu.api.deepseek.com/v1", "https://api.deepseek.com/v1"),
        ("http://api.deepseek.com/v1", "http://api.deepseek.com/v1"),
        ("https://api.deepseek.com/v1", "https://api.deepseek.com/v1?x=1"),
        ("https://api.example/acct/v1", "https://api.example/${ACCOUNT_ID}/v1"),
        ("https://api.example/acct/v1", "https://api.example/{account}/v1"),
    ],
)
def test_root_path_port_scheme_and_template_mismatches_do_not_associate(configured: str, public: str) -> None:
    """Exact match only; templated or unsafe public URLs never associate."""
    catalog = _catalog(deepseek=_provider(public, "deepseek-chat"))
    assert _resolved_id(catalog, "openai", configured) is None



_SNAPSHOT = Path(__file__).parent / "fixtures" / "models_dev" / "public_snapshot_2026-12-01.json"


def _snapshot() -> PublicCatalog:
    """Decode the checked-in public snapshot fixture."""
    return decode_catalog(json.loads(_SNAPSHOT.read_text(encoding="utf-8")))


def test_same_model_name_uses_only_official_ollama_cloud_entry() -> None:
    """Official-cloud Ollama gets the ollama-cloud entry, never Cortecs' effort list."""
    catalog = _snapshot()
    metadata = lookup_model(catalog, "ollama", "", None, "deepseek-v4.1-flash")
    assert metadata is catalog.providers["ollama-cloud"].models["deepseek-v4.1-flash"]
    assert metadata is not catalog.providers["cortecs"].models["deepseek-v4.1-flash"]


@pytest.mark.parametrize(
    "model_id",
    ["deepseek-v4.1-flash:cloud", "deepseek-v4.1-flash ", " deepseek-v4.1-flash", "DeepSeek-v4.1-flash", "deepseek-v4.1"],
)
def test_model_lookup_is_exact(model_id: str) -> None:
    """Suffixes, whitespace, case and prefixes never match another catalog key."""
    assert lookup_model(_snapshot(), "ollama", "", None, model_id) is None


def test_model_lookup_does_not_search_other_providers() -> None:
    """A model absent from the resolved provider is not borrowed from another provider."""
    assert lookup_model(_snapshot(), "openai", "", None, "deepseek-v4.1-flash") is None


def test_model_lookup_with_slashed_id_and_override() -> None:
    """Exact IDs containing slashes resolve under an explicit override on a private proxy."""
    catalog = _snapshot()
    assert lookup_model(catalog, "openai", "https://proxy.internal/v1", "evroc", "evroc/roc") is (
        catalog.providers["evroc"].models["evroc/roc"]
    )
    assert lookup_model(catalog, "openai", "https://proxy.internal/v1", "evroc", "roc") is None


def test_model_lookup_unresolved_provider_is_none() -> None:
    """An unmatched endpoint yields no metadata."""
    assert lookup_model(_snapshot(), "openai", "https://proxy.internal/v1", None, "gpt-4o") is None


def test_ipv6_authority_keeps_brackets_and_port_distinct() -> None:
    """A bracketed IPv6 host with a port never collides with a different bracketed address."""
    catalog = _catalog(v6=_provider("https://[2001:db8::1:8443]/v1", "m"))
    assert _resolved_id(catalog, "openai", "https://[2001:db8::1]:8443/v1") is None
    assert _resolved_id(catalog, "openai", "https://[2001:DB8::1:8443]:443/v1/") == "v6"


@pytest.mark.parametrize("base_url", ["\x00https://api.openai.com/v1", "https://api.openai.com/v1\x7f", "https://api.\x01openai.com/v1"])
def test_ascii_control_characters_are_rejected(base_url: str) -> None:
    """ASCII controls (incl. NUL/DEL) that urlsplit would strip never associate."""
    assert _resolved_id(OFFICIAL, "openai", base_url) is None
