"""Exact association of a provider connection with a public models.dev catalog entry.

Association only selects advisory metadata. It never changes the inference
destination or the credential owner, never guesses a provider from a model
name and never falls back from an explicit override.
"""

from __future__ import annotations

from urllib.parse import urlsplit

from adapter_endpoints import DEFAULT_ENDPOINTS
from models_dev_schema import PublicCatalog, PublicModelMetadata, PublicProvider


_OFFICIAL_ROOTS: dict[str, tuple[frozenset[str], str]] = {
    "api.openai.com": (frozenset({"", "/v1"}), "openai"),
    "api.anthropic.com": (frozenset({"", "/v1"}), "anthropic"),
    "generativelanguage.googleapis.com": (frozenset({"", "/v1beta", "/v1beta/openai"}), "google"),
    "ollama.com": (frozenset({"", "/api", "/v1"}), "ollama-cloud"),
}
# "?" and "#" catch empty query/fragment markers; braces/"$" reject templates.
_FORBIDDEN_CHARS = frozenset("?#{}$\\")


def normalize_endpoint(url: str | None) -> str | None:
    """Return a normalized HTTPS endpoint or ``None`` when it cannot associate.

    Only scheme/host case, the default HTTPS port and one trailing slash are
    normalized. Userinfo, query, fragment (even empty), templates, whitespace,
    backslashes, non-HTTPS schemes and invalid or empty ports are rejected.
    """
    if not isinstance(url, str) or any(ch in url for ch in _FORBIDDEN_CHARS) or any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in url):
        return None
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    netloc = parts.netloc
    if parts.scheme.lower() != "https" or not parts.hostname or "@" in netloc or netloc.endswith(":"):
        return None
    host = parts.hostname.lower()
    if ":" in host:  # IPv6 literal: keep the authority brackets so the port stays distinct.
        host = f"[{host}]"
    suffix = "" if port in (None, 443) else f":{port}"
    path = parts.path[:-1] if parts.path.endswith("/") else parts.path
    return f"https://{host}{suffix}{path}"


def resolve_catalog_provider(
    catalog: PublicCatalog, adapter: str, base_url: str | None, override: str | None = None
) -> PublicProvider | None:
    """Resolve the catalog provider for a connection, or ``None`` when undefined.

    Order: exact explicit ``override`` (never falls back when absent), recognized
    official HTTPS endpoint, unique exact normalized public ``api`` URL. An empty
    or ``None`` ``base_url`` uses the adapter's real effective endpoint.
    """
    if override is not None:
        return catalog.providers.get(override)
    endpoint = normalize_endpoint(base_url or DEFAULT_ENDPOINTS.get(adapter))
    if endpoint is None:
        return None
    parts = urlsplit(endpoint)
    official = _OFFICIAL_ROOTS.get(parts.netloc)
    if official is not None and parts.path in official[0]:
        return catalog.providers.get(official[1])
    matches = [provider for provider in catalog.providers.values() if normalize_endpoint(provider.api) == endpoint]
    return matches[0] if len(matches) == 1 else None


def lookup_model(
    catalog: PublicCatalog, adapter: str, base_url: str | None, override: str | None, model_id: str
) -> PublicModelMetadata | None:
    """Return metadata for the exact upstream ``model_id`` under the resolved provider only."""
    provider = resolve_catalog_provider(catalog, adapter, base_url, override)
    return provider.models.get(model_id) if provider is not None else None
