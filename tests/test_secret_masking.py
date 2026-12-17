"""Tests for secret_masking.SecretRegistry — the single masking set (design D2)."""

from __future__ import annotations

import threading
from types import SimpleNamespace

from secret_masking import SecretRegistry
from vault import VaultSnapshot


def _vault() -> VaultSnapshot:
    return VaultSnapshot.from_mapping({
        "secrets": {"API": "sk-boot-secret", "PIN": "1234"},
        "values": {"USER": "admin-user"},
    })


class TestBootSources:
    def test_snapshot_secrets_are_sources_but_values_are_not(self):
        registry = SecretRegistry.from_boot(_vault())
        assert set(registry.all_needles()) == {"sk-boot-secret", "1234"}

    def test_mcp_env_and_header_values_are_sources(self):
        servers = [
            SimpleNamespace(env={"TOKEN": "env-token-value"}, headers={}),
            SimpleNamespace(env={}, headers={"Authorization": "Bearer abcdef123"}),
        ]
        registry = SecretRegistry.from_boot(VaultSnapshot.empty(), mcp_servers=servers)
        assert set(registry.all_needles()) == {"env-token-value", "Bearer abcdef123"}


class TestViews:
    def test_log_needles_keep_only_values_of_six_or_more_chars(self):
        assert SecretRegistry.from_boot(_vault()).log_needles() == ("sk-boot-secret",)


class TestRuntimeRegistration:
    def test_registered_secret_joins_both_views(self):
        registry = SecretRegistry.from_boot(VaultSnapshot.empty())
        registry.register_secret("ya29.token-value")
        assert (registry.log_needles(), registry.all_needles()) == (
            ("ya29.token-value",), ("ya29.token-value",),
        )

    def test_concurrent_registrations_are_all_published(self):
        registry = SecretRegistry()
        tokens = [f"token-{i:04d}-value" for i in range(200)]
        threads = [threading.Thread(target=registry.register_secret, args=(t,)) for t in tokens]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert set(registry.all_needles()) == set(tokens)
        assert isinstance(registry.log_needles(), tuple)
