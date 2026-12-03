"""Dependency-free default endpoints of the supported provider adapters."""

from __future__ import annotations

DEFAULT_ENDPOINTS: dict[str, str] = {
    "openai": "https://api.openai.com/v1",
    "anthropic": "https://api.anthropic.com",
    "google": "https://generativelanguage.googleapis.com",
    "ollama": "https://ollama.com",
}
