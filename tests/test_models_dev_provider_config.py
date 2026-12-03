"""Task 1.1: optional literal ``models_dev_provider`` provider connection field."""

from __future__ import annotations

import pytest

from config_schema import ConfigError, ProviderConfig, parse_config

_BASE = {"telegram": {"bot_token": "t", "allowed_chat_ids": [1]}, "agent": {"name": "x"}}

_ADAPTERS = {
    "openai": {"type": "openai"},
    "anthropic": {"type": "anthropic"},
    "google": {"type": "google"},
    "ollama": {"type": "ollama", "api_key": "k"},
}


def _parse(entry: dict) -> ProviderConfig:
    """Parse one provider connection named ``a`` on a minimal config."""
    return parse_config({**_BASE, "providers": {"a": entry}}).providers["a"]


@pytest.mark.parametrize("adapter", sorted(_ADAPTERS))
def test_existing_connection_without_override_defaults_to_none(adapter: str) -> None:
    """Connections without the override parse unchanged with ``None``."""
    assert _parse(dict(_ADAPTERS[adapter])).models_dev_provider is None


@pytest.mark.parametrize("adapter", sorted(_ADAPTERS))
def test_override_is_accepted_for_every_adapter(adapter: str) -> None:
    """Every supported adapter accepts a literal catalog ID."""
    entry = {**_ADAPTERS[adapter], "models_dev_provider": "deepseek"}
    provider = _parse(entry)
    assert provider.models_dev_provider == "deepseek"
    assert provider.type == adapter


def test_override_does_not_change_inference_identity_or_routing() -> None:
    """An unknown catalog ID leaves name, type, URL and credential unchanged."""
    plain = _parse({"type": "openai", "base_url": "https://proxy.example/v1"})
    overridden = _parse(
        {"type": "openai", "base_url": "https://proxy.example/v1", "models_dev_provider": "no-such-catalog-id"}
    )
    assert (overridden.name, overridden.type, overridden.base_url, overridden.api_key) == (
        plain.name, plain.type, plain.base_url, plain.api_key,
    )
    assert overridden.models_dev_provider == "no-such-catalog-id"


@pytest.mark.parametrize("value", ["env:SOME_VAR", "sec:some_secret", "${UNSET_VAR_X}"])
def test_override_is_literal_and_never_resolved(value: str) -> None:
    """Reference-looking values are kept literally, never resolved."""
    assert _parse({"type": "openai", "models_dev_provider": value}).models_dev_provider == value


@pytest.mark.parametrize("value", ["", "   ", "\t\n", 3, True, None, ["deepseek"]])
def test_malformed_override_is_rejected_with_field_path(value: object) -> None:
    """Non-string, empty and whitespace-only values fail with the field path."""
    with pytest.raises(ConfigError) as error:
        _parse({"type": "openai", "models_dev_provider": value})
    assert str(error.value) == "providers.a.models_dev_provider must be a nonempty string"


def test_public_catalog_id_is_visible_in_repr() -> None:
    """The public catalog ID is shown in the connection repr."""
    assert "models_dev_provider='deepseek'" in repr(
        _parse({"type": "openai", "models_dev_provider": "deepseek"})
    )
