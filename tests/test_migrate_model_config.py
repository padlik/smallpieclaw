"""Tests for the standalone ``migrate_model_config.py`` suggestion helper."""

from __future__ import annotations

import os
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

import migrate_model_config as mmc

SCRIPT = Path(__file__).resolve().parent.parent / "migrate_model_config.py"

LEGACY_MINIMAL = """
[[models]]
name = "gpt"
provider = "openai"
model = "gpt-4o"
api_key = "env:OPENAI_KEY"
base_url = "https://api.openai.com/v1"
"""


def run_script(cwd: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    """Run the helper as a user would: a subprocess with ``cwd`` as working dir."""
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=cwd,
        capture_output=True,
        stdin=subprocess.DEVNULL,
        check=False,
    )


def parse(text: str) -> dict:
    """Run the pure transformation and parse its output."""
    return tomllib.loads(mmc.suggest(text))


class TestInvocation:
    def test_no_argument_run_reads_cwd_config(self, tmp_path: Path) -> None:
        (tmp_path / "config.toml").write_text(LEGACY_MINIMAL, encoding="utf-8")
        proc = run_script(tmp_path)
        assert proc.returncode == 0
        assert proc.stderr == b""
        out = tomllib.loads(proc.stdout.decode("utf-8"))
        assert "models" not in out
        assert out["providers"]["openai"]["type"] == "openai"

    @pytest.mark.parametrize("args", [("config.toml",), ("--help",), ("a", "b")])
    def test_any_argument_is_a_usage_error(self, tmp_path: Path, args: tuple[str, ...]) -> None:
        (tmp_path / "config.toml").write_text(LEGACY_MINIMAL, encoding="utf-8")
        proc = run_script(tmp_path, *args)
        assert proc.returncode == 2
        assert proc.stdout == b""
        assert b"usage: python migrate_model_config.py" in proc.stderr

    def test_missing_input_fails_safely(self, tmp_path: Path) -> None:
        proc = run_script(tmp_path)
        assert proc.returncode == 1
        assert proc.stdout == b""
        assert b"config.toml" in proc.stderr
        assert b"Traceback" not in proc.stderr

    def test_invalid_toml_does_not_leak_values(self, tmp_path: Path) -> None:
        (tmp_path / "config.toml").write_text('api_key = "SENTINEL-SECRET-123\n[broken', encoding="utf-8")
        proc = run_script(tmp_path)
        assert proc.returncode == 1
        assert proc.stdout == b""
        assert b"SENTINEL" not in proc.stderr
        assert b"Traceback" not in proc.stderr
        assert proc.stderr.strip() != b""

    def test_invalid_utf8_fails_safely(self, tmp_path: Path) -> None:
        (tmp_path / "config.toml").write_bytes(b"\xff\xfe\x00bad")
        proc = run_script(tmp_path)
        assert proc.returncode == 1
        assert proc.stdout == b""
        assert b"Traceback" not in proc.stderr


class TestShapes:
    def test_current_shape_passes_through_semantically(self) -> None:
        text = """
[agent]
default_model = "leftover-obsolete"
ctx_max_tokens = 1234

[providers.main]
type = "openai"
api_key = "sec:KEY"
base_url = "https://example.test/v1"

[embeddings]
provider = "openai"
"""
        assert parse(text) == tomllib.loads(text)

    def test_current_shape_without_providers_is_unchanged(self) -> None:
        text = '[agent]\nname = "x"\n'
        assert parse(text) == tomllib.loads(text)

    @pytest.mark.parametrize(
        "text",
        [
            '[llm]\nprovider = "openai"\nmodel = "m"\n',
            LEGACY_MINIMAL + '\n[providers.main]\ntype = "openai"\n',
            "models = 3\n",
            "models = []\n",
            '[[models]]\nprovider = "openai"\n',
            '[[models]]\nmodel = "m"\n',
            '[[models]]\nprovider = "madeup"\nmodel = "m"\n',
            '[[models]]\nprovider = "openai"\nmodel = "m"\napi_key = 5\n',
            "providers = 4\n" + LEGACY_MINIMAL,
            LEGACY_MINIMAL + "\n[providers.madeup]\napi_key = 'x'\n",
            "[providers.main]\napi_key = 'untyped-without-models'\n",
        ],
    )
    def test_unsupported_shapes_are_refused(self, text: str, tmp_path: Path) -> None:
        with pytest.raises(mmc.MigrationError):
            mmc.suggest(text)
        (tmp_path / "config.toml").write_text(text, encoding="utf-8")
        proc = run_script(tmp_path)
        assert proc.returncode == 1
        assert proc.stdout == b""
        assert b"Traceback" not in proc.stderr


def providers(text: str) -> dict:
    """Return the suggested ``[providers]`` table for legacy *text*."""
    return parse(text)["providers"]


def section_notes(output: str, header: str) -> str:
    """Return the generated notes/markers attached to the section introduced by *header*.

    Generated lines may sit in the comment block directly above the header (appended or
    generated sections) or inside the section body (existing sections). Retained
    original source text is never included.
    """
    lines = output.splitlines()
    idx = lines.index(header)
    above: list[str] = []
    i = idx
    while i > 0 and lines[i - 1].startswith("#"):
        i -= 1
        above.insert(0, lines[i])
    body: list[str] = []
    for line in lines[idx + 1:]:
        if line.startswith("[") or not line.strip():
            break
        body.append(line)
    generated = set(generated_lines(output))
    return "\n".join(line for line in above + body if line in generated)


GOOGLE_URL = "https://generativelanguage.googleapis.com/v1beta"
ANTHROPIC_URL = "https://api.anthropic.com/v1"


class TestConnectionReconstruction:
    def test_absent_fields_inherit_from_provider_defaults(self) -> None:
        text = """
[providers.openai]
api_key = "sec:OPENAI"
base_url = "https://proxy.test/v1"
request_timeout = 45

[[models]]
provider = "openai"
model = "m1"
"""
        assert providers(text) == {
            "openai": {
                "type": "openai",
                "api_key": "sec:OPENAI",
                "base_url": "https://proxy.test/v1",
                "request_timeout": 45,
            }
        }

    def test_model_values_beat_provider_defaults(self) -> None:
        text = """
[providers.openai]
api_key = "sec:PROV"
base_url = "https://prov.test/v1"
request_timeout = 45

[[models]]
provider = "openai"
model = "m1"
api_key = "sec:MODEL"
base_url = "https://model.test/v1"
request_timeout = 7
"""
        conn = providers(text)["openai"]
        assert (conn["api_key"], conn["base_url"], conn["request_timeout"]) == (
            "sec:MODEL", "https://model.test/v1", 7,
        )

    def test_explicit_empty_values_are_not_inherited(self) -> None:
        text = """
[providers.openai]
api_key = "sec:PROV"
base_url = "https://prov.test/v1"

[[models]]
provider = "openai"
model = "m1"
api_key = ""
base_url = ""
"""
        conn = providers(text)["openai"]
        assert conn["api_key"] == ""
        assert conn["base_url"] == ""

    def test_empty_provider_default_does_not_fill_and_timeout_defaults_to_120(self) -> None:
        text = """
[providers.openai]
api_key = ""

[[models]]
provider = "openai"
model = "m1"
base_url = "https://x.test/v1"
"""
        conn = providers(text)["openai"]
        assert conn["api_key"] == ""
        assert conn["request_timeout"] == 120

    def test_only_connection_fields_are_emitted(self) -> None:
        text = """
[[models]]
name = "n"
provider = "openai"
model = "m1"
api_key = "k"
base_url = "https://x.test/v1"
max_tokens = 10
temperature = 0.2
top_p = 0.9
vision = true
reasoning = true
aliases = ["a"]
context_window = 5
max_retries = 1
retry_delay = 1
"""
        assert set(providers(text)["openai"]) == {"type", "api_key", "base_url", "request_timeout"}

    def test_distinct_secret_references_become_separate_connections(self) -> None:
        text = """
[providers.openai]
api_key = "sec:ONE"
base_url = "https://x.test/v1"

[[models]]
provider = "openai"
model = "a"

[[models]]
provider = "openai"
model = "b"
api_key = "sec:TWO"
"""
        conns = providers(text)
        assert list(conns) == ["openai", "openai-2"]
        assert conns["openai"]["api_key"] == "sec:ONE"
        assert conns["openai-2"]["api_key"] == "sec:TWO"

    def test_equal_tuples_share_and_ids_follow_first_model_order(self) -> None:
        text = """
[[models]]
provider = "google"
model = "g1"
api_key = "k1"

[[models]]
provider = "openai"
model = "o1"
api_key = "k2"
base_url = "https://a.test/v1"

[[models]]
provider = "openai"
model = "o2"
api_key = "k2"
base_url = "https://a.test/v1"

[[models]]
provider = "openai"
model = "o3"
api_key = "k2"
base_url = "https://b.test/v1"

[[models]]
provider = "openai"
model = "o4"
api_key = "k2"
base_url = "https://a.test/v1"
request_timeout = 9
"""
        conns = providers(text)
        assert list(conns) == ["google", "openai", "openai-2", "openai-3"]
        assert conns["openai-2"]["base_url"] == "https://b.test/v1"
        assert conns["openai-3"]["request_timeout"] == 9

    def test_google_and_anthropic_use_historical_endpoints_without_duplicates(self) -> None:
        text = """
[[models]]
provider = "google"
model = "g1"
api_key = "k"
base_url = "https://ignored-one.test"

[[models]]
provider = "google"
model = "g2"
api_key = "k"
base_url = "https://ignored-two.test"

[[models]]
provider = "anthropic"
model = "a1"
api_key = "k"
"""
        output = mmc.suggest(text)
        conns = tomllib.loads(output)["providers"]
        assert set(conns) == {"google", "anthropic"}
        assert conns["google"]["base_url"] == GOOGLE_URL
        assert conns["anthropic"]["base_url"] == ANTHROPIC_URL
        google_note = section_notes(output, "[providers.google]")
        assert "providers.google.base_url" in google_note
        generated = only_comments(output)
        assert "ignored-one" not in generated and "ignored-two" not in generated
        assert 'base_url = "https://ignored-one.test"' in output  # retained original source
        assert "ignored-one" not in tomllib.loads(output)["providers"]["google"]["base_url"]
        assert section_notes(output, "[providers.anthropic]") == ""

    def test_hardcoded_endpoint_matching_value_needs_no_warning(self) -> None:
        text = f'[[models]]\nprovider = "google"\nmodel = "g"\nbase_url = "{GOOGLE_URL}"\n'
        assert section_notes(mmc.suggest(text), "[providers.google]") == ""

    @pytest.mark.parametrize("adapter", ["openai", "openrouter"])
    def test_missing_endpoint_is_not_invented(self, adapter: str) -> None:
        text = f'[[models]]\nprovider = "{adapter}"\nmodel = "m"\napi_key = "k"\n'
        output = mmc.suggest(text)
        assert tomllib.loads(output)["providers"][adapter]["base_url"] == ""
        assert f"providers.{adapter}.base_url" in section_notes(output, f"[providers.{adapter}]")

    def test_blank_ollama_endpoint_is_local_with_cloud_only_warning(self) -> None:
        text = '[[models]]\nprovider = "ollama"\nmodel = "m"\napi_key = "k"\n'
        output = mmc.suggest(text)
        assert tomllib.loads(output)["providers"]["ollama"]["base_url"] == "http://localhost:11434"
        note = section_notes(output, "[providers.ollama]")
        assert "providers.ollama.base_url" in note
        assert "cloud" in note.lower()

    def test_unused_provider_default_account_is_preserved_last(self) -> None:
        text = """
[providers.anthropic]
api_key = "sec:UNUSED"
request_timeout = 33

[providers.openai]
api_key = "sec:USED"
base_url = "https://x.test/v1"

[[models]]
provider = "openai"
model = "m"
"""
        conns = providers(text)
        assert set(conns) == {"openai", "anthropic"}
        assert conns["openai"]["api_key"] == "sec:USED"
        assert conns["anthropic"] == {
            "type": "anthropic",
            "api_key": "sec:UNUSED",
            "base_url": ANTHROPIC_URL,
            "request_timeout": 33,
        }

    def test_unused_account_equal_to_used_connection_is_shared(self) -> None:
        text = """
[providers.openai]
api_key = "k"
base_url = "https://x.test/v1"

[[models]]
provider = "openai"
model = "m"
"""
        assert list(providers(text)) == ["openai"]

    def test_references_stay_opaque_and_output_is_deterministic(self) -> None:
        text = """
[[models]]
provider = "openai"
model = "a"
api_key = "env:SAME"
base_url = "https://x.test/v1"

[[models]]
provider = "openai"
model = "b"
api_key = "sec:SAME"
base_url = "https://x.test/v1"
"""
        conns = providers(text)
        assert [c["api_key"] for c in conns.values()] == ["env:SAME", "sec:SAME"]
        assert mmc.suggest(text) == mmc.suggest(text)

    def test_warning_comments_never_echo_input_values(self) -> None:
        text = """
[[models]]
name = "SENTINEL-NAME"
provider = "google"
model = "SENTINEL-MODEL"
api_key = "sec:SENTINEL-KEY"
base_url = "https://SENTINEL-HOST.test"
"""
        comment_text = "\n".join(
            generated_lines(mmc.suggest(text))
        )
        assert comment_text
        assert "SENTINEL" not in comment_text


OPENAI_ACTIVE = """
[agent]
{agent}

[[models]]
provider = "openai"
model = "chat-model"
api_key = "sec:MAIN"
base_url = "https://main.test/v1"

[[models]]
provider = "anthropic"
model = "claude-x"
api_key = "sec:CLAUDE"
"""


def embeddings(text: str) -> dict:
    """Return the suggested ``[embeddings]`` table."""
    return parse(text)["embeddings"]


def section_note(text: str, header: str) -> str:
    """Return the warning comments directly above *header* in the suggestion."""
    return section_notes(mmc.suggest(text), header)


class TestEmbeddings:
    def test_missing_section_copies_the_effective_active_model(self) -> None:
        text = OPENAI_ACTIVE.format(agent='default_model = "claude-x"')
        emb = embeddings(text)
        # anthropic has no native embeddings: openai-compatible, raw (not chat) endpoint
        assert emb == {
            "provider": "openai",
            "base_url": "",
            "api_key": "sec:CLAUDE",
            "model": "claude-x",
        }
        assert "embeddings" in section_note(text, "[embeddings]")

    def test_missing_section_with_empty_default_uses_first_model_and_warns(self) -> None:
        text = OPENAI_ACTIVE.format(agent="")
        emb = embeddings(text)
        assert emb == {
            "provider": "openai",
            "base_url": "https://main.test/v1",
            "api_key": "sec:MAIN",
            "model": "chat-model",
        }
        note = section_note(text, "[embeddings]")
        assert "support" in note

    def test_google_active_model_uses_the_hardcoded_embedding_endpoint(self) -> None:
        text = '[[models]]\nprovider = "google"\nmodel = "gem"\napi_key = "k"\nbase_url = "https://ignored.test"\n'
        emb = embeddings(text)
        assert emb["provider"] == "google"
        assert emb["base_url"] == GOOGLE_URL
        assert (emb["api_key"], emb["model"]) == ("k", "gem")

    def test_absent_key_uses_provider_table_but_empty_key_uses_active_model(self) -> None:
        base = """
[providers.openai]
api_key = "sec:TABLE"
base_url = "https://table.test/v1"

[embeddings]
provider = "openai"
model = "emb-1"
{extra}

[[models]]
provider = "openai"
model = "chat"
api_key = "sec:ACTIVE"
base_url = "https://active.test/v1"
"""
        absent = embeddings(base.format(extra=""))
        assert (absent["api_key"], absent["base_url"]) == ("sec:TABLE", "https://table.test/v1")
        empty = embeddings(base.format(extra='api_key = ""\nbase_url = ""'))
        assert (empty["api_key"], empty["base_url"]) == ("sec:ACTIVE", "https://active.test/v1")

    def test_explicit_embedding_values_beat_everything(self) -> None:
        text = """
[embeddings]
api_key = "sec:EMB"
base_url = "https://emb.test/v1"
model = "emb-1"

[[models]]
provider = "openai"
model = "chat"
api_key = "sec:ACTIVE"
base_url = "https://active.test/v1"
"""
        assert embeddings(text) == {
            "provider": "openai",
            "base_url": "https://emb.test/v1",
            "api_key": "sec:EMB",
            "model": "emb-1",
        }

    def test_absent_provider_defaults_to_openai_table_not_active_adapter(self) -> None:
        text = """
[providers.openai]
api_key = "sec:OPENAI-TABLE"

[embeddings]
base_url = "https://emb.test/v1"
model = "emb-1"

[[models]]
provider = "anthropic"
model = "claude"
api_key = "sec:CLAUDE"
"""
        assert embeddings(text)["api_key"] == "sec:OPENAI-TABLE"

    def test_google_embeddings_section_uses_historical_endpoint(self) -> None:
        text = """
[embeddings]
provider = "google"
api_key = "sec:G"
base_url = "https://custom-ignored.test"
model = "text-embedding-004"

[[models]]
provider = "openai"
model = "chat"
"""
        output = mmc.suggest(text)
        emb = tomllib.loads(output)["embeddings"]
        assert emb["provider"] == "google" and emb["base_url"] == GOOGLE_URL
        assert emb["model"] == "text-embedding-004"
        assert "embeddings.base_url" in section_notes(output, "[embeddings]")
        assert "custom-ignored" not in only_comments(output)
        assert "custom-ignored" not in str(emb)

    def test_non_native_adapter_becomes_openai_compatible_with_its_own_route(self) -> None:
        text = """
[embeddings]
provider = "anthropic"
api_key = "sec:COMPAT"
base_url = "https://compat.test/v1"
model = "compat-embed"

[[models]]
provider = "anthropic"
model = "claude"
api_key = "sec:CLAUDE"
"""
        output = mmc.suggest(text)
        emb = tomllib.loads(output)["embeddings"]
        assert emb == {
            "provider": "openai",
            "base_url": "https://compat.test/v1",
            "api_key": "sec:COMPAT",
            "model": "compat-embed",
        }
        assert "compat" in section_notes(output, "[embeddings]").lower()
        embeddings_block = output.split("[embeddings]\n")[1].split("\n\n")[0]
        assert "api.anthropic.com" not in embeddings_block

    def test_missing_model_is_empty_with_warning_not_fabricated(self) -> None:
        text = """
[embeddings]
api_key = "k"
base_url = "https://emb.test/v1"

[[models]]
provider = "openai"
model = "chat"
"""
        output = mmc.suggest(text)
        assert tomllib.loads(output)["embeddings"]["model"] == ""
        assert "text-embedding-3-small" not in output
        assert "embeddings.model" in section_notes(output, "[embeddings]")

    def test_invalid_main_default_does_not_invent_embedding_fallback(self) -> None:
        text = OPENAI_ACTIVE.format(agent='default_model = "no-such-id"')
        output = mmc.suggest(text)
        emb = tomllib.loads(output)["embeddings"]
        assert emb == {"provider": "", "base_url": "", "api_key": "", "model": ""}
        note = section_notes(output, "[embeddings]")
        assert "embeddings.provider" in note and "embeddings.model" in note
        assert "no-such-id" not in only_comments(output)

    def test_default_matches_upstream_id_only_not_alias_or_name(self) -> None:
        text = """
[agent]
default_model = "friendly"

[[models]]
name = "friendly"
provider = "openai"
model = "real-id"
aliases = ["friendly"]
"""
        emb = embeddings(text)
        assert emb["model"] == ""

    def test_unresolved_section_values_use_empty_fallback_with_warning(self) -> None:
        text = """
[agent]
default_model = "missing"

[embeddings]
model = "emb-1"

[[models]]
provider = "openai"
model = "chat"
"""
        output = mmc.suggest(text)
        emb = tomllib.loads(output)["embeddings"]
        assert emb["model"] == "emb-1" and emb["base_url"] == ""
        note = section_notes(output, "[embeddings]")
        assert "embeddings.base_url" in note

    def test_other_embedding_keys_are_preserved(self) -> None:
        text = """
[embeddings]
model = "emb"
dimensions = 256

[[models]]
provider = "openai"
model = "chat"
base_url = "https://x.test/v1"
"""
        assert embeddings(text)["dimensions"] == 256


GRAPH_MODELS = """
[[models]]
name = "Main"
provider = "openai"
model = "gpt-main"
api_key = "sec:MAIN"
base_url = "https://main.test/v1"

[[models]]
name = "Claude"
provider = "anthropic"
model = "claude-3"
api_key = "sec:CLAUDE"
base_url = "https://ignored.test"
aliases = ["Sonnet", "writer"]

[[models]]
name = "Local"
provider = "ollama"
model = "llama"
api_key = "sec:OLLAMA"
"""


def graph(text: str) -> dict:
    """Return the suggested ``[graph_memory]`` table."""
    return parse(text)["graph_memory"]


class TestGraphExtraction:
    def test_alias_selects_another_provider_with_adapter_and_historical_endpoint(self) -> None:
        text = (
            '[agent]\ndefault_model = "gpt-main"\n\n'
            '[graph_memory]\nenabled = true\nextraction_model = "SONNET"\nmax_entities = 7\n'
        ) + GRAPH_MODELS
        out = graph(text)
        assert out["extraction_provider"] == "anthropic"
        assert out["extraction_base_url"] == ANTHROPIC_URL
        assert out["extraction_api_key"] == "sec:CLAUDE"
        assert out["extraction_model"] == "claude-3"
        assert out["enabled"] is True and out["max_entities"] == 7
        assert "providers" in parse(text) and "anthropic" in parse(text)["providers"]

    def test_exact_id_beats_name_and_name_beats_alias(self) -> None:
        text = """
[graph_memory]
extraction_model = "x"

[[models]]
name = "other"
provider = "openai"
model = "id-1"
aliases = ["x"]
base_url = "https://a.test/v1"

[[models]]
name = "X"
provider = "openai"
model = "id-2"
base_url = "https://a.test/v1"
"""
        assert graph(text)["extraction_model"] == "id-2"
        exact = text.replace('extraction_model = "x"', 'extraction_model = "id-1"')
        assert graph(exact)["extraction_model"] == "id-1"

    def test_name_match_picks_first_model_sharing_the_resolved_upstream_id(self) -> None:
        text = """
[graph_memory]
extraction_model = "second-name"

[[models]]
name = "first-name"
provider = "openai"
model = "same-id"
api_key = "k1"
base_url = "https://a.test/v1"

[[models]]
name = "second-name"
provider = "anthropic"
model = "same-id"
api_key = "k2"
"""
        out = graph(text)
        assert (out["extraction_provider"], out["extraction_api_key"]) == ("openai", "k1")

    def test_graph_falls_back_to_old_default_by_alias_then_warns(self) -> None:
        text = (
            '[agent]\ndefault_model = "claude-3"\n\n'
            '[graph_memory]\nenabled = false\nextraction_model = "nope-SENTINEL"\n'
        ) + GRAPH_MODELS
        output = mmc.suggest(text)
        out = tomllib.loads(output)["graph_memory"]
        assert out["extraction_model"] == "claude-3" and out["enabled"] is False
        note = section_notes(output, "[graph_memory]")
        assert "graph_memory.extraction_model" in note
        assert "SENTINEL" not in only_comments(output)
        assert '# extraction_model = "nope-SENTINEL"' in output  # retained original statement

    def test_graph_falls_back_to_first_model_and_warns_when_nothing_resolves(self) -> None:
        text = '[agent]\ndefault_model = "missing"\n\n[graph_memory]\nextraction_model = "alsomissing"\n' + GRAPH_MODELS
        output = mmc.suggest(text)
        assert tomllib.loads(output)["graph_memory"]["extraction_model"] == "gpt-main"
        assert "graph_memory.extraction_model" in section_notes(output, "[graph_memory]")

    def test_selector_defaults_to_old_default_without_warning_when_it_resolves(self) -> None:
        text = '[agent]\ndefault_model = "Sonnet"\n' + GRAPH_MODELS
        # exact match only for the main client; graph resolves the alias like old graph code
        output = mmc.suggest(text)
        assert tomllib.loads(output)["graph_memory"]["extraction_model"] == "claude-3"

    def test_absent_graph_section_is_materialized_without_enabling(self) -> None:
        out = graph(GRAPH_MODELS)
        assert set(out) == {
            "extraction_provider", "extraction_base_url", "extraction_api_key", "extraction_model",
        }
        assert out["extraction_model"] == "gpt-main"

    def test_disabled_graph_keeps_enabled_false_and_unrelated_options(self) -> None:
        text = '[graph_memory]\nenabled = false\nkeep = "me"\n' + GRAPH_MODELS
        out = graph(text)
        assert out["enabled"] is False and out["keep"] == "me"
        assert out["extraction_provider"] == "openai"

    def test_endpoint_warnings_follow_the_resolved_model(self) -> None:
        text = '[graph_memory]\nextraction_model = "llama"\n' + GRAPH_MODELS
        output = mmc.suggest(text)
        assert tomllib.loads(output)["graph_memory"]["extraction_base_url"] == "http://localhost:11434"
        assert "graph_memory.extraction_base_url" in section_notes(output, "[graph_memory]")

    def test_graph_is_independent_of_an_invalid_main_default(self) -> None:
        text = '[agent]\ndefault_model = "missing"\n' + GRAPH_MODELS
        out = graph(text)
        assert out["extraction_model"] == "gpt-main"


def agent_of(text: str) -> dict:
    """Return the suggested ``[agent]`` table."""
    return parse(text)["agent"]


def only_comments(output: str) -> str:
    """Return every generated explanation/marker line (retained source is excluded)."""
    return "\n".join(generated_lines(output))


RETRY_MODELS = """
[providers.openai]
api_key = "k"
base_url = "https://x.test/v1"
max_retries = 8
retry_delay = 3

[[models]]
provider = "openai"
model = "main"

[[models]]
provider = "openai"
model = "second"
max_retries = 1
retry_delay = 1
"""


class TestCleanup:
    def test_obsolete_agent_keys_removed_and_unrelated_values_kept(self) -> None:
        text = """
[agent]
name = "keeper"
default_model = "SENTINEL-DEFAULT"
background_model = "SENTINEL-BG"
fallback_model = "SENTINEL-FB"
fallback_models = ["SENTINEL-FB2"]
ctx_max_tokens = 4242
diagnose_empty_responses = true
compaction_threshold_tokens = 9000

[telegram]
note = "unrelated SENTINEL-KEEP"

[[models]]
provider = "openai"
model = "SENTINEL-DEFAULT"
base_url = "https://x.test/v1"
"""
        output = mmc.suggest(text)
        agent = tomllib.loads(output)["agent"]
        for gone in (
            "default_model", "background_model", "fallback_model", "fallback_models",
            "ctx_max_tokens", "diagnose_empty_responses",
        ):
            assert gone not in agent
        assert agent["name"] == "keeper" and agent["compaction_threshold_tokens"] == 9000
        assert tomllib.loads(output)["telegram"] == {"note": "unrelated SENTINEL-KEEP"}
        note = section_notes(output, "[agent]")
        for path in ("agent.default_model", "agent.fallback_models", "agent.diagnose_empty_responses"):
            assert path in note
        assert "/models" in note
        assert "SENTINEL" not in only_comments(output)

    def test_context_limit_is_not_renamed(self) -> None:
        text = '[agent]\nctx_max_tokens = 4242\n' + RETRY_MODELS
        output = mmc.suggest(text)
        agent = tomllib.loads(output)["agent"]
        assert "ctx_max_tokens" not in agent and "compaction_threshold_tokens" not in agent
        note = section_notes(output, "[agent]")
        assert "agent.compaction_threshold_tokens" in note and "60000" in note
        assert "4242" not in only_comments(output)

    def test_models_table_removal_is_explained_beside_the_first_model_block(self) -> None:
        text = '[[models]]\nname = "SENTINEL"\nprovider = "openai"\nmodel = "m"\nbase_url = "https://x.test/v1"\n'
        output = mmc.suggest(text)
        lines = output.splitlines()
        note = lines[lines.index("# --- BEGIN deprecated: models ---") - 1]
        assert note.startswith(mmc.NOTE_PREFIX + "[[models]] was removed")
        assert "/models" in only_comments(output)
        assert "SENTINEL" not in only_comments(output)

    def test_retries_copy_the_active_model_with_provider_inheritance(self) -> None:
        text = RETRY_MODELS
        agent = agent_of(text)
        assert (agent["max_retries"], agent["retry_delay"]) == (8, 3)

    def test_retries_use_model_values_then_defaults(self) -> None:
        text = '[agent]\ndefault_model = "second"\n' + RETRY_MODELS
        agent = agent_of(text)
        assert (agent["max_retries"], agent["retry_delay"]) == (1, 1)
        plain = '[[models]]\nprovider = "openai"\nmodel = "m"\nbase_url = "https://x.test/v1"\n'
        assert (agent_of(plain)["max_retries"], agent_of(plain)["retry_delay"]) == (5, 2)

    def test_explicit_agent_retries_take_precedence(self) -> None:
        text = '[agent]\nmax_retries = 0\nretry_delay = 0.5\n' + RETRY_MODELS
        agent = agent_of(text)
        assert (agent["max_retries"], agent["retry_delay"]) == (0, 0.5)
        partial = agent_of('[agent]\nmax_retries = 0\n' + RETRY_MODELS)
        assert (partial["max_retries"], partial["retry_delay"]) == (0, 3)

    def test_retry_comments_explain_agent_wide_policy_and_differences(self) -> None:
        output = mmc.suggest(RETRY_MODELS)
        note = section_notes(output, "[agent]")
        assert "agent.max_retries" in note and "agent-wide" in note
        assert "differ" in note
        same = mmc.suggest('[[models]]\nprovider = "openai"\nmodel = "m"\nbase_url = "https://x.test/v1"\n')
        assert "differ" not in section_notes(same, "[agent]")

    def test_unknown_active_model_leaves_retries_uninferred_with_warning(self) -> None:
        text = '[agent]\ndefault_model = "missing"\n' + RETRY_MODELS
        output = mmc.suggest(text)
        agent = tomllib.loads(output)["agent"]
        assert "max_retries" not in agent and "retry_delay" not in agent
        assert "agent.max_retries" in section_notes(output, "[agent]")

    def test_retired_retry_timeout_is_removed_with_resume_guidance(self) -> None:
        text = '[llm_error_handling]\nretry_timeout_seconds = 999\nother = "kept"\n' + RETRY_MODELS
        output = mmc.suggest(text)
        section = tomllib.loads(output)["llm_error_handling"]
        assert section == {"other": "kept"}
        note = section_notes(output, "[llm_error_handling]")
        assert "retry_timeout_seconds" in note and "/resume" in note
        assert "999" not in only_comments(output)

    def test_agent_table_is_created_when_absent(self) -> None:
        output = mmc.suggest(RETRY_MODELS)
        assert "[agent]" in output.splitlines()

    def test_current_shape_keeps_leftover_obsolete_keys(self) -> None:
        text = '[agent]\nctx_max_tokens = 1\n[llm_error_handling]\nretry_timeout_seconds = 3\n[providers.a]\ntype = "openai"\n'
        output = mmc.suggest(text)
        assert tomllib.loads(output) == tomllib.loads(text)
        assert only_comments(output) == ""


def same(left: object, right: object) -> bool:
    """Type-strict, NaN-aware equality for parsed TOML values."""
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(same(left[k], right[k]) for k in left)
    if isinstance(left, list):
        return len(left) == len(right) and all(same(a, b) for a, b in zip(left, right, strict=True))
    if isinstance(left, float) and left != left:
        return right != right
    return left == right


UNRELATED = '''
title = "Ünïcode ✓ \\"quoted\\" back\\\\slash\\ttab"
pi = 3.14159
big = 1e+22
neg_zero = -0.0
inf_value = inf
nan_value = nan
flag = false
odt = 1979-05-27T07:32:00-08:00
utc = 1979-05-27T07:32:00Z
ldt = 1979-05-27T07:32:00.5
day = 1979-05-27
clock = 07:32:00
mixed = [1, 2, 3]
nested = [[1, 2], ["a", {x = 1}]]
ctrl = "bell\\u0007 del\\u007f"

[mcp_servers.fs]
command = "npx"
args = ["-y", "@scope/server", "--root", "/tmp"]
timeout = 30

[mcp_servers.fs.env]
TOKEN = "sec:MCP_TOKEN"
"odd key" = "env:FROM_ENV"
"dotted.key" = 1

[mcp_servers.fs.headers]
Authorization = "env:AUTH"

[[tools]]
name = "a"
tags = ["x"]

[[tools]]
name = "b"
limits = {max = 1, when = 2024-01-01}

[empty]

[deep.er.table]
"ключ" = "значение"
'''

LEGACY_WITH_UNRELATED = UNRELATED + '''
[[models]]
provider = "openai"
model = "m"
api_key = "env:K"
base_url = "https://x.test/v1"
'''


class TestSerialization:
    def test_unrelated_values_round_trip_exactly(self) -> None:
        out = parse(LEGACY_WITH_UNRELATED)
        original = tomllib.loads(UNRELATED)
        for key, value in original.items():
            assert same(out[key], value), key

    def test_current_shape_round_trips_every_value_type(self) -> None:
        assert same(parse(UNRELATED), tomllib.loads(UNRELATED))

    def test_credential_and_reference_strings_are_opaque(self) -> None:
        text = '[[models]]\nprovider = "openai"\nmodel = "m"\napi_key = "sec:\\"weird\\\\ref"\nbase_url = "https://x/v1"\n'
        assert parse(text)["providers"]["openai"]["api_key"] == 'sec:"weird\\ref'

    def test_unrenderable_output_is_never_published(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.chdir(tmp_path)
        (tmp_path / "config.toml").write_text(LEGACY_MINIMAL, encoding="utf-8")
        monkeypatch.setattr(mmc, "_render", lambda *args: "broken = [\n")
        assert mmc.main([]) == 1
        captured = capsys.readouterr()
        assert captured.out == ""
        assert "render" in captured.err

    def test_rendering_that_changes_values_is_rejected(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(mmc, "_render", lambda *args: 'a = "different"\n')
        with pytest.raises(mmc.MigrationError):
            mmc.suggest('a = "original"\n' + LEGACY_MINIMAL)

    def test_warning_placement_is_deterministic_and_before_sections(self) -> None:
        text = RETRY_MODELS + '\n[zeta]\nvalue = 1\n'
        first = mmc.suggest(text)
        assert first == mmc.suggest(text)
        lines = first.splitlines()
        models_note = lines[lines.index("# --- BEGIN deprecated: models ---") - 1]
        assert models_note.startswith(mmc.NOTE_PREFIX + "[[models]]")
        idx = lines.index("[agent]")
        block = section_notes(first, "[agent]").splitlines()
        assert block
        assert lines[idx - len(block) - 1] == ""


# ---------------------------------------------------------------------------
# Boundary proofs (task 2.2)
# ---------------------------------------------------------------------------

GUARD = r'''
import json, os, runpy, sys

root = os.path.realpath(os.getcwd())
report_path, script = sys.argv[1], sys.argv[2]
events = {"cwd_opens": [], "blocked": [], "imports": []}
WRITE = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
BLOCKED = {"socket.connect", "socket.getaddrinfo", "socket.gethostbyname", "subprocess.Popen",
           "os.system", "os.exec", "os.posix_spawn", "os.spawn", "os.fork", "ctypes.dlopen"}


def hook(event, args):
    if event == "open" and isinstance(args[0], (str, bytes, os.PathLike)):
        real = os.path.realpath(os.fsdecode(args[0]))
        if real == root or real.startswith(root + os.sep):
            flags = args[2] if isinstance(args[2], int) else 0
            mode = args[1] or ""
            events["cwd_opens"].append([os.path.relpath(real, root), bool(flags & WRITE) or any(c in mode for c in "wax+")])
    elif event in BLOCKED:
        events["blocked"].append(event)
    elif event == "import":
        events["imports"].append(args[0])


class Boom:
    def __getattr__(self, name):
        raise AssertionError("environment access")
    __getitem__ = __contains__ = __iter__ = __len__ = lambda self, *a: (_ for _ in ()).throw(AssertionError("environment access"))


sys.addaudithook(hook)
os.environ = Boom()
os.getenv = lambda *a, **k: (_ for _ in ()).throw(AssertionError("environment access"))
import builtins
builtins.input = lambda *a: (_ for _ in ()).throw(AssertionError("prompt"))
code = 0
sys.argv = [script]
try:
    runpy.run_path(script, run_name="__main__")
except SystemExit as exc:
    code = exc.code or 0
with open(report_path, "w") as fh:
    json.dump(events, fh)
sys.exit(code)
'''

FORBIDDEN_IMPORTS = {
    "config_schema", "scheduler", "main", "llm_client", "xdg", "graph_memory", "model_registry",
    "httpx", "requests", "urllib.request", "socket", "subprocess", "secrets_vault",
}


def run_guarded(cwd: Path, report_dir: Path, script: Path = SCRIPT) -> tuple[subprocess.CompletedProcess[bytes], dict]:
    """Run *script* in *cwd* under an audit-hook guard; return result and its event report."""
    import json

    guard = report_dir / "guard.py"
    guard.write_text(GUARD, encoding="utf-8")
    report = report_dir / "report.json"
    proc = subprocess.run(
        [sys.executable, str(guard), str(report), str(script)],
        cwd=cwd, capture_output=True, stdin=subprocess.DEVNULL, check=False,
        env={"SENTINEL_ENV_SECRET": "resolved-env-secret-value", "PATH": "/usr/bin:/bin"},
    )
    return proc, json.loads(report.read_text(encoding="utf-8"))


def snapshot(directory: Path) -> dict[str, tuple[bytes, int]]:
    """Content and mtime of every file below *directory*."""
    return {
        str(p.relative_to(directory)): (p.read_bytes(), p.stat().st_mtime_ns)
        for p in sorted(directory.rglob("*")) if p.is_file()
    }


def populate_neighbours(directory: Path) -> None:
    """Create scheduler/selection/cache/secret files the helper must never touch."""
    (directory / "scheduler.toml").write_text('[[jobs]]\nname = "SENTINEL-JOB"\n', encoding="utf-8")
    (directory / "data").mkdir()
    (directory / "data" / "model_selection.json").write_text('{"active": "SENTINEL-SEL"}', encoding="utf-8")
    (directory / "data" / "model_cache.json").write_text('{"cache": []}', encoding="utf-8")
    (directory / "secrets.json").write_text('{"MAIN": "SENTINEL-VAULT"}', encoding="utf-8")


BOUNDARY_CONFIG = """
[agent]
default_model = "gpt-4o"

[[models]]
provider = "openai"
model = "gpt-4o"
api_key = "env:SENTINEL_ENV_SECRET"
base_url = "https://api.openai.com/v1"

[[models]]
provider = "google"
model = "gem"
api_key = "sec:MAIN"
"""


class TestBoundaries:
    def test_guard_detects_violations(self, tmp_path: Path) -> None:
        cwd, reports = tmp_path / "cwd", tmp_path / "reports"
        cwd.mkdir()
        reports.mkdir()
        rogue = reports / "rogue.py"
        rogue.write_text(
            "import os, socket\nopen('other.txt','w').write('x')\n"
            "open('config.toml').read()\n"
            "try:\n    socket.create_connection(('127.0.0.1', 9), timeout=0.2)\nexcept OSError:\n    pass\n"
            "os.system('true')\n",
            encoding="utf-8",
        )
        (cwd / "config.toml").write_text("a = 1\n", encoding="utf-8")
        _, report = run_guarded(cwd, reports, rogue)
        assert ["other.txt", True] in report["cwd_opens"]
        assert "socket.connect" in report["blocked"] and "os.system" in report["blocked"]
        assert "socket" in report["imports"]

    def test_success_touches_only_the_input_and_nothing_external(self, tmp_path: Path) -> None:
        cwd, reports = tmp_path / "cwd", tmp_path / "reports"
        cwd.mkdir()
        reports.mkdir()
        (cwd / "config.toml").write_text(BOUNDARY_CONFIG, encoding="utf-8")
        populate_neighbours(cwd)
        before = snapshot(cwd)
        proc, report = run_guarded(cwd, reports)
        assert proc.returncode == 0 and proc.stderr == b""
        assert snapshot(cwd) == before
        assert {rel for rel, _ in report["cwd_opens"]} == {"config.toml"}
        assert not any(writing for _, writing in report["cwd_opens"])
        assert report["blocked"] == []
        assert not FORBIDDEN_IMPORTS & set(report["imports"])
        text = proc.stdout.decode("utf-8")
        assert "env:SENTINEL_ENV_SECRET" in text and "sec:MAIN" in text
        for resolved in ("resolved-env-secret-value", "SENTINEL-VAULT", "SENTINEL-JOB", "SENTINEL-SEL"):
            assert resolved not in text
        tomllib.loads(text)

    @pytest.mark.parametrize(
        "content", ['key = "SENTINEL-BAD\n[', '[[models]]\nprovider = "madeup"\nmodel = "SENTINEL-M"\n']
    )
    def test_failures_are_also_side_effect_free_and_value_free(self, tmp_path: Path, content: str) -> None:
        cwd, reports = tmp_path / "cwd", tmp_path / "reports"
        cwd.mkdir()
        reports.mkdir()
        (cwd / "config.toml").write_text(content, encoding="utf-8")
        populate_neighbours(cwd)
        before = snapshot(cwd)
        proc, report = run_guarded(cwd, reports)
        assert proc.returncode == 1 and proc.stdout == b""
        assert b"SENTINEL" not in proc.stderr and b"Traceback" not in proc.stderr
        assert snapshot(cwd) == before
        assert report["blocked"] == []

    def test_usage_error_reads_nothing(self, tmp_path: Path) -> None:
        (tmp_path / "config.toml").write_text(BOUNDARY_CONFIG, encoding="utf-8")
        before = snapshot(tmp_path)
        assert run_script(tmp_path, "x").returncode == 2
        assert snapshot(tmp_path) == before

    def test_current_shape_subprocess_is_a_passthrough(self, tmp_path: Path) -> None:
        text = '[providers.a]\ntype = "openai"\napi_key = "env:K"\nbase_url = "https://x/v1"\n\n[embeddings]\nmodel = "m"\n'
        (tmp_path / "config.toml").write_text(text, encoding="utf-8")
        proc = run_script(tmp_path)
        assert proc.returncode == 0 and proc.stderr == b""
        assert tomllib.loads(proc.stdout.decode()) == tomllib.loads(text)

    def test_source_imports_only_standard_library(self) -> None:
        import ast

        allowed = {"__future__", "io", "math", "os", "sys", "dataclasses", "datetime", "pathlib", "typing", "tomllib", "tomli"}
        tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
        imported = {
            (a.name if isinstance(node, ast.Import) else node.module or "").split(".")[0]
            for node in ast.walk(tree) if isinstance(node, (ast.Import, ast.ImportFrom))
            for a in (node.names if isinstance(node, ast.Import) else [node])
        }
        assert imported <= allowed

    def test_warnings_and_errors_never_leak_sentinels(self, tmp_path: Path) -> None:
        text = """
[agent]
default_model = "SENTINEL-DEFAULT"
fallback_models = ["SENTINEL-FB"]
ctx_max_tokens = 7777

[llm_error_handling]
retry_timeout_seconds = 31337

[graph_memory]
extraction_model = "SENTINEL-GRAPH"

[embeddings]
provider = "env:SENTINEL-PROVIDER"
api_key = "sec:SENTINEL-EMB"
base_url = "https://SENTINEL-EMB.test"

[[models]]
name = "SENTINEL-NAME"
provider = "google"
model = "SENTINEL-MODEL"
api_key = "sec:SENTINEL-KEY"
base_url = "https://SENTINEL-HOST.test"
aliases = ["SENTINEL-ALIAS"]

[[models]]
provider = "ollama"
model = "SENTINEL-OLLAMA"
max_retries = 99
"""
        output = mmc.suggest(text)
        assert only_comments(output)
        for needle in ("SENTINEL", "7777", "31337", "99"):
            assert needle not in only_comments(output)

    def test_helper_then_daemon_still_rejects_legacy_without_side_effects(self, tmp_path: Path) -> None:
        from exceptions import ConfigError
        from config_schema import parse_config

        legacy = tmp_path / "config.toml"
        legacy.write_text(BOUNDARY_CONFIG, encoding="utf-8")
        populate_neighbours(tmp_path)
        with pytest.raises(ConfigError) as before:
            parse_config(tomllib.loads(legacy.read_text(encoding="utf-8")))
        snap = snapshot(tmp_path)
        proc = run_script(tmp_path)
        assert proc.returncode == 0 and proc.stdout
        assert snapshot(tmp_path) == snap
        with pytest.raises(ConfigError) as after:
            parse_config(tomllib.loads(legacy.read_text(encoding="utf-8")))
        assert str(after.value) == str(before.value)
        message = str(after.value)
        assert "[[models]]" in message and "/models" in message
        assert "migrate_model_config" not in message and "helper" not in message.lower()


class TestReviewFindingProviderDefaultsAlwaysPreserved:
    OVERRIDDEN = """
[providers.openai]
api_key = "sec:A"
base_url = "https://a.test/v1"
request_timeout = 30

[[models]]
provider = "openai"
model = "m1"
api_key = "sec:B"
base_url = "https://b.test/v1"
"""

    def test_default_account_overridden_by_every_model_is_kept_after_model_tuples(self) -> None:
        conns = providers(self.OVERRIDDEN)
        assert list(conns) == ["openai", "openai-2"]
        assert conns["openai"]["api_key"] == "sec:B"
        assert conns["openai-2"] == {
            "type": "openai", "api_key": "sec:A", "base_url": "https://a.test/v1", "request_timeout": 30,
        }

    def test_default_account_equal_to_an_inheriting_model_is_not_duplicated(self) -> None:
        text = self.OVERRIDDEN + '\n[[models]]\nprovider = "openai"\nmodel = "m2"\n'
        conns = providers(text)
        assert list(conns) == ["openai", "openai-2"]
        assert conns["openai-2"]["api_key"] == "sec:A"
        assert conns["openai"]["api_key"] == "sec:B"

    def test_defaults_follow_all_model_groups_in_file_order(self) -> None:
        text = """
[providers.anthropic]
api_key = "sec:C"
[providers.openai]
api_key = "sec:A"
base_url = "https://a.test/v1"

[[models]]
provider = "openai"
model = "m1"
api_key = "sec:B"
base_url = "https://b.test/v1"
[[models]]
provider = "google"
model = "g"
"""
        conns = providers(text)
        assert set(conns) == {"openai", "google", "anthropic", "openai-2"}
        assert (conns["openai"]["api_key"], conns["openai-2"]["api_key"]) == ("sec:B", "sec:A")
        assert conns["anthropic"]["api_key"] == "sec:C"


class TestReviewFindingReferenceDependentTargets:
    REPRO = """
[agent]
default_model = "env:ACTIVE"

[[models]]
provider = "openai"
model = "chat"
api_key = "sec:KEYA"
base_url = "https://a.test/v1"

[[models]]
provider = "openai"
model = "env:ACTIVE"
api_key = "sec:KEYB"
base_url = "https://b.test/v1"
"""

    def test_reference_default_does_not_select_a_reference_named_model(self) -> None:
        output = mmc.suggest(self.REPRO)
        out = tomllib.loads(output)
        assert out["embeddings"] == {"provider": "", "base_url": "", "api_key": "", "model": ""}
        assert "max_retries" not in out["agent"]
        assert "agent.default_model" in only_comments(output)
        assert "KEYB" not in only_comments(output)

    def test_graph_ignores_unresolvable_default_and_uses_documented_first_model(self) -> None:
        output = mmc.suggest(self.REPRO)
        graph_out = tomllib.loads(output)["graph_memory"]
        assert graph_out["extraction_api_key"] == "sec:KEYA"
        assert graph_out["extraction_model"] == "chat"
        assert "agent.default_model" in section_notes(output, "[graph_memory]")

    @pytest.mark.parametrize("default", ["sec:X", "prefix-${VAR}", "env:X"])
    def test_any_reference_form_in_default_is_unrecovered(self, default: str) -> None:
        text = f'[agent]\ndefault_model = "{default}"\n[[models]]\nprovider = "openai"\nmodel = "{default}"\nbase_url = "https://x/v1"\n'
        out = tomllib.loads(mmc.suggest(text))
        assert out["embeddings"]["model"] == ""

    def test_reference_model_id_before_a_literal_match_is_ambiguous(self) -> None:
        text = """
[agent]
default_model = "plain"

[[models]]
provider = "openai"
model = "env:MAYBE-PLAIN"
api_key = "sec:REF"
base_url = "https://r.test/v1"

[[models]]
provider = "openai"
model = "plain"
api_key = "sec:LIT"
base_url = "https://l.test/v1"
"""
        assert tomllib.loads(mmc.suggest(text))["embeddings"]["api_key"] == ""

    def test_literal_match_before_a_reference_model_id_still_resolves(self) -> None:
        text = """
[agent]
default_model = "plain"

[[models]]
provider = "openai"
model = "plain"
api_key = "sec:LIT"
base_url = "https://l.test/v1"

[[models]]
provider = "openai"
model = "env:LATER"
"""
        assert tomllib.loads(mmc.suggest(text))["embeddings"]["api_key"] == "sec:LIT"

    def test_graph_selector_reference_falls_back_with_warning(self) -> None:
        text = """
[agent]
default_model = "second"

[graph_memory]
extraction_model = "env:SEL"

[[models]]
provider = "openai"
model = "first"
api_key = "sec:ONE"
base_url = "https://a.test/v1"

[[models]]
provider = "openai"
model = "second"
api_key = "sec:TWO"
base_url = "https://b.test/v1"
"""
        output = mmc.suggest(text)
        assert tomllib.loads(output)["graph_memory"]["extraction_api_key"] == "sec:TWO"
        assert "graph_memory.extraction_model" in section_notes(output, "[graph_memory]")

    def test_reference_name_or_alias_before_literal_match_is_ambiguous_for_graph(self) -> None:
        text = """
[graph_memory]
extraction_model = "wanted"

[[models]]
name = "env:MAYBE"
provider = "openai"
model = "first"
api_key = "sec:ONE"
base_url = "https://a.test/v1"

[[models]]
name = "wanted"
provider = "openai"
model = "second"
api_key = "sec:TWO"
base_url = "https://b.test/v1"
"""
        output = mmc.suggest(text)
        assert tomllib.loads(output)["graph_memory"]["extraction_model"] == "first"
        assert "graph_memory.extraction_model" in section_notes(output, "[graph_memory]")


class TestReviewFindingMissingCredentialsAndProviders:
    NO_KEY = '[[models]]\nprovider = "google"\nmodel = "gem"\n'

    def test_missing_auxiliary_credentials_warn_and_still_succeed(self, tmp_path: Path) -> None:
        (tmp_path / "config.toml").write_text(self.NO_KEY, encoding="utf-8")
        proc = run_script(tmp_path)
        assert proc.returncode == 0 and proc.stderr == b""
        output = proc.stdout.decode("utf-8")
        assert "embeddings.api_key" in section_notes(output, "[embeddings]")
        assert "graph_memory.extraction_api_key" in section_notes(output, "[graph_memory]")
        parsed = tomllib.loads(output)
        assert parsed["embeddings"]["api_key"] == "" and parsed["graph_memory"]["extraction_api_key"] == ""

    def test_present_credentials_produce_no_credential_warning(self) -> None:
        output = mmc.suggest('[[models]]\nprovider = "google"\nmodel = "gem"\napi_key = "sec:K"\n')
        assert "api_key" not in section_notes(output, "[embeddings]")
        assert "api_key" not in section_notes(output, "[graph_memory]")

    def test_explicit_empty_embedding_key_filled_from_active_model_does_not_warn(self) -> None:
        text = '[embeddings]\napi_key = ""\nmodel = "e"\n[[models]]\nprovider = "openai"\nmodel = "c"\napi_key = "sec:K"\nbase_url = "https://x/v1"\n'
        output = mmc.suggest(text)
        assert "embeddings.api_key is empty" not in section_notes(output, "[embeddings]")
        assert tomllib.loads(output)["embeddings"]["api_key"] == "sec:K"

    def test_unsupported_literal_embedding_provider_is_a_shape_error(self, tmp_path: Path) -> None:
        text = '[embeddings]\nprovider = "SENTINEL-madeup"\nmodel = "e"\n' + LEGACY_MINIMAL
        with pytest.raises(mmc.MigrationError):
            mmc.suggest(text)
        (tmp_path / "config.toml").write_text(text, encoding="utf-8")
        proc = run_script(tmp_path)
        assert proc.returncode == 1 and proc.stdout == b"" and b"SENTINEL" not in proc.stderr

    @pytest.mark.parametrize("adapter", ["anthropic", "ollama"])
    def test_supported_non_native_adapters_still_map_to_compatible_openai(self, adapter: str) -> None:
        text = f'[embeddings]\nprovider = "{adapter}"\nmodel = "e"\nbase_url = "https://c/v1"\napi_key = "k"\n' + LEGACY_MINIMAL
        output = mmc.suggest(text)
        assert tomllib.loads(output)["embeddings"]["provider"] == "openai"
        assert "compat" in section_notes(output, "[embeddings]").lower()

    def test_reference_dependent_embedding_provider_is_preserved_and_warned(self) -> None:
        text = '[embeddings]\nprovider = "env:SENTINEL-P"\nmodel = "e"\nbase_url = "https://c/v1"\napi_key = "k"\n' + LEGACY_MINIMAL
        output = mmc.suggest(text)
        emb = tomllib.loads(output)["embeddings"]
        assert emb["provider"] == "env:SENTINEL-P" and emb["base_url"] == "https://c/v1"
        note = section_notes(output, "[embeddings]")
        assert "embeddings.provider" in note and "SENTINEL" not in note
        assert "compatible" not in note.lower()

    def test_empty_embedding_provider_keeps_legacy_compatible_fallback(self) -> None:
        text = '[embeddings]\nprovider = ""\nmodel = "e"\nbase_url = "https://c/v1"\n' + LEGACY_MINIMAL
        output = mmc.suggest(text)
        assert tomllib.loads(output)["embeddings"]["provider"] == "openai"
        assert "embeddings.provider" in section_notes(output, "[embeddings]")


class TestReviewFindingResourceFailures:
    HUGE_INT = "SENTINEL_KEY = 1\nx = " + "1" * 5000 + "\n"
    DEEP = "SENTINEL_KEY = 1\nx = " + "[" * 1000 + "]" * 1000 + "\n"

    @pytest.mark.parametrize("text", [HUGE_INT, DEEP], ids=["huge-int", "deep-nesting"])
    def test_parser_resource_limits_are_safe_errors(self, text: str, tmp_path: Path) -> None:
        with pytest.raises(mmc.MigrationError) as info:
            mmc.suggest(text)
        assert "SENTINEL" not in str(info.value)
        (tmp_path / "config.toml").write_text(text, encoding="utf-8")
        proc = run_script(tmp_path)
        assert proc.returncode == 1 and proc.stdout == b""
        assert proc.stderr.startswith(b"migrate_model_config: ")
        assert b"Traceback" not in proc.stderr and b"SENTINEL" not in proc.stderr

    @pytest.mark.parametrize("target", ["_render", "_same"])
    @pytest.mark.parametrize("error", [RecursionError, ValueError])
    def test_render_and_verification_resource_failures_are_safe(
        self, monkeypatch: pytest.MonkeyPatch, target: str, error: type[Exception]
    ) -> None:
        def boom(*args: object) -> None:
            raise error("SENTINEL-detail")

        monkeypatch.setattr(mmc, target, boom)
        with pytest.raises(mmc.MigrationError) as info:
            mmc.suggest(LEGACY_MINIMAL)
        assert "SENTINEL" not in str(info.value)

    def test_main_reports_resource_failure_without_stdout(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.chdir(tmp_path)
        (tmp_path / "config.toml").write_text(self.DEEP, encoding="utf-8")
        assert mmc.main([]) == 1
        captured = capsys.readouterr()
        assert captured.out == "" and "Traceback" not in captured.err


class TestPanelAdvisories:
    GRAPH_MODELS_TEXT = """
[[models]]
provider = "openai"
model = "first"
api_key = "sec:ONE"
base_url = "https://a.test/v1"
"""

    def test_failing_default_selector_names_agent_default_model_field(self) -> None:
        text = '[agent]\ndefault_model = "SENTINEL-missing"\n' + self.GRAPH_MODELS_TEXT
        note = section_notes(mmc.suggest(text), "[graph_memory]")
        assert "agent.default_model" in note
        assert "graph_memory.extraction_model" not in note
        assert "SENTINEL" not in note

    def test_failing_explicit_extraction_selector_still_names_that_field(self) -> None:
        text = '[graph_memory]\nextraction_model = "SENTINEL-missing"\n' + self.GRAPH_MODELS_TEXT
        note = section_notes(mmc.suggest(text), "[graph_memory]")
        assert "graph_memory.extraction_model" in note and "SENTINEL" not in note

    def test_unknown_main_and_empty_embedding_url_gives_one_precise_warning(self, tmp_path: Path) -> None:
        text = (
            '[agent]\ndefault_model = "missing"\n\n[embeddings]\nmodel = "e"\napi_key = "k"\n'
            + self.GRAPH_MODELS_TEXT
        )
        output = mmc.suggest(text)
        note = section_notes(output, "[embeddings]")
        assert note.count("embeddings.base_url") == 1
        assert tomllib.loads(output)["embeddings"]["base_url"] == ""
        (tmp_path / "config.toml").write_text(text, encoding="utf-8")
        assert run_script(tmp_path).returncode == 0

    def test_typical_legacy_suggestion_is_accepted_by_current_validation(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from config_schema import parse_config

        for name in ("MAIN_KEY", "CLAUDE_KEY", "EMB_KEY", "BOT_TOKEN"):
            monkeypatch.setenv(name, f"fake-{name}-value")
        legacy = """
[telegram]
bot_token = "env:BOT_TOKEN"

[agent]
default_model = "gpt-4o"
ctx_max_tokens = 8000
max_retries = 3

[providers.openai]
api_key = "env:MAIN_KEY"
base_url = "https://api.openai.com/v1"

[embeddings]
model = "text-embedding-3-small"

[graph_memory]
enabled = false
extraction_model = "Claude"

[[models]]
name = "GPT"
provider = "openai"
model = "gpt-4o"
max_tokens = 4096

[[models]]
name = "Claude"
provider = "anthropic"
model = "claude-3"
api_key = "env:CLAUDE_KEY"
"""
        suggestion = tomllib.loads(mmc.suggest(legacy))
        cfg = parse_config(suggestion)
        assert set(cfg.providers) == {"openai", "anthropic"}
        assert cfg.providers["openai"].api_key == "env:MAIN_KEY"
        assert cfg.providers["anthropic"].base_url == ANTHROPIC_URL
        assert cfg.embeddings.provider == "openai" and cfg.embeddings.unavailable_reason == ""
        assert cfg.embeddings.base_url == "https://api.openai.com/v1"
        assert cfg.embeddings.model == "text-embedding-3-small"
        assert cfg.graph_memory.enabled is False
        assert cfg.graph_memory.extraction_provider == "anthropic"
        assert cfg.graph_memory.extraction_model == "claude-3"
        assert cfg.agent.max_retries == 3


# ---------------------------------------------------------------------------
# Source-preserving rendering (revised contract)
# ---------------------------------------------------------------------------


def spans(text: str) -> list[tuple[str, tuple[str, ...], str]]:
    """Return ``(kind, key, exact source text)`` for every scanned statement."""
    return [(s.kind, s.key, text[s.start:s.end]) for s in mmc._scan(text)]


class TestSourceSpans:
    def test_assignments_headers_comments_and_blank_lines(self) -> None:
        text = 'a = 1\n# standalone\n\n  [t]   # header comment\nb = "x" # inline\nlast = 2'
        assert spans(text) == [
            ("kv", ("a",), "a = 1\n"),
            ("table", ("t",), "  [t]   # header comment\n"),
            ("kv", ("b",), 'b = "x" # inline\n'),
            ("kv", ("last",), "last = 2"),
        ]

    def test_string_contents_never_end_a_statement(self) -> None:
        text = (
            's = "has # hash and \\" quote [x]"\n'
            "l = 'C:\\path # not comment'\n"
            'm = """\n[agent]\ndefault_model = "no"\n# not a comment\n""""\n'
            "n = '''\n[[models]]\n'''\n"
            "after = 1\n"
        )
        kinds = [(k, key) for k, key, _ in spans(text)]
        assert kinds == [("kv", ("s",)), ("kv", ("l",)), ("kv", ("m",)), ("kv", ("n",)), ("kv", ("after",))]
        assert spans(text)[2][2].endswith('""""\n')

    def test_multiline_arrays_and_inline_tables(self) -> None:
        text = (
            "arr = [\n  1, # one\n\n  # standalone in array\n  \"]\", [2, 3],\n]\n"
            'it = { a = "}", b = [1, 2] }\n'
            "x = 1\n"
        )
        result = spans(text)
        assert [r[1] for r in result] == [("arr",), ("it",), ("x",)]
        arr = mmc._scan(text)[0]
        comment_line = text.index("  # standalone")
        assert comment_line in arr.exempt
        assert text.index("  1, # one") not in arr.exempt

    def test_dates_with_space_separator_and_crlf(self) -> None:
        text = "d = 1979-05-27 07:32:00Z\r\n[t]\r\nk = 1\r\n"
        assert spans(text) == [
            ("kv", ("d",), "d = 1979-05-27 07:32:00Z\r\n"),
            ("table", ("t",), "[t]\r\n"),
            ("kv", ("k",), "k = 1\r\n"),
        ]

    def test_quoted_and_dotted_keys_and_array_tables(self) -> None:
        text = '[ "a b" . c ]\n"q.k" . \'lit\' = 1\n[[ arr . t ]]\n'
        assert [(k, key) for k, key, _ in spans(text)] == [
            ("table", ("a b", "c")),
            ("kv", ("q.k", "lit")),
            ("aot", ("arr", "t")),
        ]

    def test_unmappable_spans_fail_safely_without_reserialization(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.setattr(mmc, "_scan", lambda text: [])
        with pytest.raises(mmc.MigrationError):
            mmc.suggest(LEGACY_MINIMAL)
        monkeypatch.chdir(tmp_path)
        (tmp_path / "config.toml").write_text(LEGACY_MINIMAL, encoding="utf-8")
        assert mmc.main([]) == 1
        captured = capsys.readouterr()
        assert captured.out == "" and "Traceback" not in captured.err


def owned(text: str) -> list[tuple[tuple[str, ...], tuple[str, ...], int]]:
    """Return ``(logical names, context, AoT element index)`` per statement."""
    return [(o.names, o.ctx, o.index) for o in mmc._own(text, tomllib.loads(text))]


class TestLogicalOwnership:
    def test_quoted_dotted_root_and_header_keys(self) -> None:
        text = (
            '"agent".default_model = "x"\n'
            'embeddings = { model = "m" }\n'
            '[ "graph_memory" ]\nextraction_model = "y"\nopts.depth = 2\n'
        )
        assert owned(text) == [
            (("agent", "default_model"), (), -1),
            (("embeddings",), (), -1),
            (("graph_memory",), ("graph_memory",), -1),
            (("graph_memory", "extraction_model"), ("graph_memory",), -1),
            (("graph_memory", "opts", "depth"), ("graph_memory",), -1),
        ]

    def test_interleaved_nested_tables_keep_their_owner(self) -> None:
        text = '[mcp_servers.a]\ncmd = "x"\n[agent]\nname = "n"\n[mcp_servers.a.env]\nTOKEN = "env:T"\n'
        names = [o[0] for o in owned(text)]
        assert names[-1] == ("mcp_servers", "a", "env", "TOKEN")
        assert names[3] == ("agent", "name")

    def test_arrays_of_tables_and_their_subtables(self) -> None:
        text = (
            '[[mcp_servers]]\nname = "one"\n[mcp_servers.env]\nK = "env:K"\n'
            '[[mcp_servers]]\nname = "two"\n[mcp_servers.oauth]\nscope = "s"\n'
            '[[models]]\nprovider = "openai"\n[[models]]\nprovider = "google"\n'
        )
        result = owned(text)
        mcp = [(names, idx) for names, _, idx in result if names[0] == "mcp_servers"]
        assert mcp == [
            (("mcp_servers",), 0), (("mcp_servers", "name"), 0),
            (("mcp_servers", "env"), 0), (("mcp_servers", "env", "K"), 0),
            (("mcp_servers",), 1), (("mcp_servers", "name"), 1),
            (("mcp_servers", "oauth"), 1), (("mcp_servers", "oauth", "scope"), 1),
        ]
        assert [idx for names, _, idx in result if names[0] == "models"] == [0, 0, 1, 1]

    def test_statement_missing_from_parsed_structure_fails_safely(self) -> None:
        text = 'a = 1\n[t]\nb = 2\n'
        with pytest.raises(mmc.MigrationError):
            mmc._own(text, {"a": 1, "t": {}})


def splice_disabling(text: str, labelled: list[tuple[int, str, list[str]]], eof: list[str] | None = None) -> str:
    """Disable the statements at the given indices with labels/notes and splice."""
    stmts = mmc._scan(text)
    edits = mmc._Edits(text)
    for index, label, notes in labelled:
        edits.disable([stmts[index]], label, notes)
    if eof is not None:
        edits.insert(len(text), 2, eof)
    return mmc._splice(text, edits)


class TestSplicer:
    def test_complete_multiline_statements_are_disabled_line_by_line(self) -> None:
        text = (
            'keep = 1\nold = """\n[agent]\n# looks like comment\n\n  x\n"""  # tail\n'
            "arr = [\n  1,\n  # inner comment\n\n  2,\n]\nafter = 2\n"
        )
        out = splice_disabling(text, [(1, "models", ["note one"]), (2, "providers", [])])
        assert out == (
            "keep = 1\n"
            "# migration: note one\n"
            "# --- BEGIN deprecated: models ---\n"
            '# old = """\n# [agent]\n# # looks like comment\n\n#   x\n# """  # tail\n'
            "# --- END deprecated: models ---\n"
            "# --- BEGIN deprecated: providers ---\n"
            "# arr = [\n#   1,\n  # inner comment\n\n#   2,\n# ]\n"
            "# --- END deprecated: providers ---\n"
            "after = 2\n"
        )
        assert tomllib.loads(out) == {"keep": 1, "after": 2}

    def test_original_marker_like_comments_are_plain_text(self) -> None:
        text = "# --- BEGIN deprecated: models ---\nold = 1\n# --- END deprecated: models ---\nkeep = 2\n"
        out = splice_disabling(text, [(0, "models", [])])
        assert out == (
            "# --- BEGIN deprecated: models ---\n"
            "# --- BEGIN deprecated: models ---\n# old = 1\n# --- END deprecated: models ---\n"
            "# --- END deprecated: models ---\nkeep = 2\n"
        )
        assert tomllib.loads(out) == {"keep": 2}

    def test_inserted_lines_use_first_line_ending_and_copied_lines_keep_theirs(self) -> None:
        text = "a = 1\r\nold = 2\nb = 3\r\n"
        out = splice_disabling(text, [(1, "models", [])])
        assert out == (
            "a = 1\r\n# --- BEGIN deprecated: models ---\r\n# old = 2\n"
            "# --- END deprecated: models ---\r\nb = 3\r\n"
        )

    def test_append_after_unterminated_final_line_stays_unterminated(self) -> None:
        out = splice_disabling("a = 1\nold = 2", [(1, "models", [])], eof=["[agent]", "x = 1"])
        assert out == (
            "a = 1\n# --- BEGIN deprecated: models ---\n# old = 2\n"
            "# --- END deprecated: models ---\n[agent]\nx = 1"
        )

    def test_append_keeps_final_newline_and_defaults_to_lf(self) -> None:
        assert splice_disabling("old = 2\n", [], eof=["x = 1"]) == "old = 2\nx = 1\n"
        assert splice_disabling("old = 2", [], eof=["x = 1"]) == "old = 2\nx = 1"
        crlf = splice_disabling("old = 2\r\n", [], eof=["x = 1"])
        assert crlf == "old = 2\r\nx = 1\r\n"


def generated_lines(output: str) -> list[str]:
    """Lines the helper generated as explanations or markers (never original text)."""
    return [
        line for line in output.splitlines()
        if line.startswith(mmc.NOTE_PREFIX) or line.startswith(("# --- BEGIN deprecated:", "# --- END deprecated:"))
    ]


def assert_preserved(original: str, output: str) -> None:
    """Every original line appears in order, verbatim or behind an added ``# `` prefix."""
    remaining = original.split("\n")
    out_lines = output.split("\n")
    j = 0
    for line in out_lines:
        if j < len(remaining) and line in (remaining[j], "# " + remaining[j]):
            j += 1
    assert j == len(remaining), f"original line {j} missing: {remaining[j]!r}"


def block(output: str, label: str) -> list[str]:
    """Return the lines between the first BEGIN/END marker pair for *label*."""
    lines = output.splitlines()
    begin = lines.index(f"# --- BEGIN deprecated: {label} ---")
    end = lines.index(f"# --- END deprecated: {label} ---", begin)
    return lines[begin + 1:end]


LEGACY_LAYOUT = """# top comment
[agent]
  default_model  = "gpt-4o" # pick SENTINEL-INLINE
name = "bot"
fallback_models = [
  "SENTINEL-FB",  # backup
]
ctx_max_tokens = 4242

[llm_error_handling]
retry_timeout_seconds = 31337
notify = true

[providers.openai]
api_key = "sec:SENTINEL-KEY"
base_url = "https://api.openai.test/v1"
max_retries = 8

# first model
[[models]]
name = "GPT"
provider = "openai"
model = "gpt-4o"

temperature = 0.3   # tuned

[[models]]
name = "Claude"
provider = "anthropic"
model = "claude-3"
api_key = "env:CLAUDE"
"""


class TestCleanupInPlace:
    def test_deprecated_agent_statement_keeps_indentation_and_inline_comment(self) -> None:
        out = mmc.suggest(LEGACY_LAYOUT)
        lines = out.splitlines()
        begin = lines.index("# --- BEGIN deprecated: agent.default_model ---")
        assert lines[begin - 1].startswith(mmc.NOTE_PREFIX + "agent.default_model")
        assert lines[begin + 1] == '#   default_model  = "gpt-4o" # pick SENTINEL-INLINE'
        assert lines[begin + 2] == "# --- END deprecated: agent.default_model ---"
        assert lines[begin + 3] == 'name = "bot"'
        assert "default_model" not in tomllib.loads(out)["agent"]

    def test_multiline_fallback_and_context_limit_are_disabled_with_guidance(self) -> None:
        out = mmc.suggest(LEGACY_LAYOUT)
        assert block(out, "agent.fallback_models") == ["# fallback_models = [", '#   "SENTINEL-FB",  # backup', "# ]"]
        assert block(out, "agent.ctx_max_tokens") == ["# ctx_max_tokens = 4242"]
        ctx_note = [g for g in generated_lines(out) if "agent.ctx_max_tokens" in g]
        assert ctx_note and "agent.compaction_threshold_tokens" in ctx_note[0] and "60000" in ctx_note[0]
        agent = tomllib.loads(out)["agent"]
        assert "ctx_max_tokens" not in agent and "compaction_threshold_tokens" not in agent
        assert "fallback_models" not in agent

    def test_retry_timeout_is_disabled_with_resume_guidance(self) -> None:
        out = mmc.suggest(LEGACY_LAYOUT)
        assert block(out, "llm_error_handling.retry_timeout_seconds") == ["# retry_timeout_seconds = 31337"]
        assert any("/resume" in g for g in generated_lines(out))
        assert tomllib.loads(out)["llm_error_handling"] == {"notify": True}

    def test_model_blocks_stay_commented_in_place_with_their_comments(self) -> None:
        out = mmc.suggest(LEGACY_LAYOUT)
        lines = out.splitlines()
        first = lines.index("# [[models]]")
        assert lines[first - 1] == "# --- BEGIN deprecated: models ---"
        assert "# first model" in lines[:first]
        assert block(out, "models") == [
            "# [[models]]", '# name = "GPT"', '# provider = "openai"', '# model = "gpt-4o"', "",
            "# temperature = 0.3   # tuned",
        ]
        assert out.count("# --- BEGIN deprecated: models ---") == 2
        assert "models" not in tomllib.loads(out)

    def test_retry_policy_still_becomes_agent_wide(self) -> None:
        agent = tomllib.loads(mmc.suggest(LEGACY_LAYOUT))["agent"]
        assert (agent["name"], agent["max_retries"], agent["retry_delay"]) == ("bot", 8, 2)

    def test_generated_text_is_value_free_while_originals_are_retained(self) -> None:
        out = mmc.suggest(LEGACY_LAYOUT)
        generated = "\n".join(generated_lines(out))
        for needle in ("SENTINEL", "4242", "31337", "gpt-4o", "claude-3", "CLAUDE"):
            assert needle not in generated
        assert '#   "SENTINEL-FB",  # backup' in out
        assert_preserved(LEGACY_LAYOUT, out)


PROVIDER_LAYOUT = """[providers.openai]
api_key = "sec:A"
base_url = "https://a.test/v1"

[[models]]
provider = "openai"
model = "m1"

[[models]]
provider = "openai"
model = "m2"
api_key = "sec:B"
"""


class TestProviderPlacement:
    def test_connections_follow_the_commented_original_provider_section(self) -> None:
        lines = mmc.suggest(PROVIDER_LAYOUT).splitlines()
        begin = lines.index("# --- BEGIN deprecated: providers ---")
        models = lines.index("# --- BEGIN deprecated: models ---")
        assert begin > 0 and all(ln.startswith(mmc.NOTE_PREFIX) for ln in lines[:begin])
        expected = [
            "# --- BEGIN deprecated: providers ---",
            "# [providers.openai]",
            '# api_key = "sec:A"',
            '# base_url = "https://a.test/v1"',
            "# --- END deprecated: providers ---",
            "",
            "[providers.openai]",
            'type = "openai"',
            'api_key = "sec:A"',
            'base_url = "https://a.test/v1"',
            "request_timeout = 120",
            "",
            "[providers.openai-2]",
            'type = "openai"',
            'api_key = "sec:B"',
            'base_url = "https://a.test/v1"',
            "request_timeout = 120",
            "",
        ]
        assert lines[begin:begin + len(expected)] == expected
        assert all(ln.startswith(mmc.NOTE_PREFIX) for ln in lines[begin + len(expected):models])
        assert all("sec:" not in ln for ln in lines[:begin])

    def test_no_connections_are_placed_beside_model_blocks(self) -> None:
        out = mmc.suggest(PROVIDER_LAYOUT)
        after_first_model = out.split("# --- BEGIN deprecated: models ---", 1)[1]
        assert "\n[providers." not in after_first_model

    def test_unused_default_account_stays_with_its_original_section(self) -> None:
        text = (
            '[providers.anthropic]\napi_key = "sec:UNUSED"\n\n'
            '[providers.openai]\napi_key = "sec:A"\nbase_url = "https://a.test/v1"\n\n'
            '[[models]]\nprovider = "openai"\nmodel = "m"\napi_key = "sec:B"\nbase_url = "https://b.test/v1"\n'
        )
        out = mmc.suggest(text)
        lines = out.splitlines()
        anthropic_end = lines.index("# --- END deprecated: providers ---")
        assert lines[anthropic_end + 2] == "[providers.anthropic]"
        assert lines.index("[providers.openai]") < lines.index("[providers.openai-2]")
        assert lines.index("[providers.anthropic]") < lines.index("[providers.openai]")
        assert list(tomllib.loads(out)["providers"]) == ["anthropic", "openai", "openai-2"] or set(
            tomllib.loads(out)["providers"]) == {"anthropic", "openai", "openai-2"}
        assert tomllib.loads(out)["providers"]["openai-2"]["api_key"] == "sec:A"

    def test_adapters_without_sections_go_before_first_model_in_first_model_order(self) -> None:
        text = (
            '[agent]\nname = "n"\n\n'
            '[[models]]\nprovider = "google"\nmodel = "g"\n\n'
            '[[models]]\nprovider = "anthropic"\nmodel = "a"\n'
        )
        out = mmc.suggest(text)
        lines = out.splitlines()
        first_model = lines.index("# --- BEGIN deprecated: models ---")
        google, anthropic = lines.index("[providers.google]"), lines.index("[providers.anthropic]")
        assert google < anthropic < first_model
        assert lines.index('name = "n"') < google
        assert_preserved(text, out)

    def test_root_context_insertion_uses_dotted_keys(self) -> None:
        text = 'title = "t"\nmodels = [{ provider = "openai", model = "m", base_url = "https://x/v1" }]\nlater = 1\n'
        out = mmc.suggest(text)
        assert "\n[providers." not in out
        assert 'providers.openai.type = "openai"' in out
        parsed = tomllib.loads(out)
        assert parsed["later"] == 1 and parsed["providers"]["openai"]["base_url"] == "https://x/v1"


GOOGLE_MODEL = '\n[[models]]\nprovider = "google"\nmodel = "gem"\napi_key = "sec:G"\n'


class TestAuxiliaryPlacement:
    def test_changed_field_is_replaced_beside_its_commented_original(self) -> None:
        text = (
            '[embeddings]\nprovider = "google"   # g\nbase_url = "https://custom.test"\n'
            'model = "text-embedding-004"\n[embeddings.extra]\nx = 1\n' + GOOGLE_MODEL
        )
        out = mmc.suggest(text)
        lines = out.splitlines()
        end = lines.index("# --- END deprecated: embeddings.base_url ---")
        assert block(out, "embeddings.base_url") == ['# base_url = "https://custom.test"']
        assert lines[end + 1] == f'base_url = "{GOOGLE_URL}"'
        assert lines[end + 2] == 'model = "text-embedding-004"'
        assert lines[end + 3] == 'api_key = "sec:G"'
        assert lines[end + 4] == "[embeddings.extra]"
        assert 'provider = "google"   # g' in lines
        parsed = tomllib.loads(out)
        assert parsed["embeddings"]["extra"] == {"x": 1}
        assert parsed["embeddings"]["api_key"] == "sec:G"
        assert_preserved(text, out)

    def test_graph_selector_replacement_and_missing_fields_stay_in_section(self) -> None:
        text = (
            '[graph_memory]\nenabled = false\nextraction_model = "Sonnet"  # alias\nmax_entities = 3\n\n'
            '[telegram]\nx = 1\n' + GRAPH_MODELS
        )
        out = mmc.suggest(text)
        lines = out.splitlines()
        assert block(out, "graph_memory.extraction_model") == ['# extraction_model = "Sonnet"  # alias']
        end = lines.index("# --- END deprecated: graph_memory.extraction_model ---")
        assert lines[end + 1] == 'extraction_model = "claude-3"'
        telegram = lines.index("[telegram]")
        added = [ln for ln in lines[end:telegram] if ln.startswith("extraction_")]
        assert {ln.split(" =")[0] for ln in added} == {
            "extraction_model", "extraction_provider", "extraction_base_url", "extraction_api_key",
        }
        parsed = tomllib.loads(out)
        assert parsed["graph_memory"]["enabled"] is False and parsed["graph_memory"]["max_entities"] == 3
        assert parsed["telegram"] == {"x": 1}

    def test_dotted_keys_get_sibling_assignments_without_a_new_table(self) -> None:
        text = 'embeddings.model = "e"\ngraph_memory.extraction_model = "Sonnet"\nkeep = 1\n' + GRAPH_MODELS
        out = mmc.suggest(text)
        assert "[embeddings]" not in out and "[graph_memory]" not in out
        lines = out.splitlines()
        end = lines.index("# --- END deprecated: graph_memory.extraction_model ---")
        assert lines[end + 1] == 'graph_memory.extraction_model = "claude-3"'
        assert any(ln.startswith("embeddings.provider = ") for ln in lines)
        parsed = tomllib.loads(out)
        assert parsed["keep"] == 1 and parsed["embeddings"]["model"] == "e"
        assert parsed["graph_memory"]["extraction_provider"] == "anthropic"

    def test_inline_section_is_disabled_and_completed_in_one_assignment(self) -> None:
        text = 'embeddings = { model = "e", dimensions = 8 }\nkeep = 1\n' + GOOGLE_MODEL
        out = mmc.suggest(text)
        assert block(out, "embeddings") == ['# embeddings = { model = "e", dimensions = 8 }']
        lines = out.splitlines()
        replacement = lines[lines.index("# --- END deprecated: embeddings ---") + 1]
        assert replacement.startswith("embeddings = {")
        parsed = tomllib.loads(out)
        assert parsed["embeddings"]["dimensions"] == 8 and parsed["embeddings"]["model"] == "e"
        assert "[embeddings]" not in out

    def test_absent_sections_append_in_order_without_enabling_graph(self) -> None:
        text = '[telegram]\nx = 1\n' + GOOGLE_MODEL.rstrip("\n")
        out = mmc.suggest(text)
        lines = out.splitlines()
        order = [lines.index(h) for h in ("[agent]", "[embeddings]", "[graph_memory]")]
        assert order == sorted(order) and order[0] > lines.index("# --- END deprecated: models ---")
        assert not out.endswith("\n")
        assert "enabled" not in tomllib.loads(out)["graph_memory"]
        assert_preserved(text, out)

    def test_unchanged_fields_are_copied_verbatim(self) -> None:
        text = '[embeddings]\nprovider   =   "openai"   # spaced\nbase_url = \'https://e.test/v1\'\napi_key = "sec:E"\nmodel = "e"\n' + LEGACY_MINIMAL
        out = mmc.suggest(text)
        assert text.split("\n[[models]]")[0] in out
        assert "deprecated: embeddings" not in out


class TestPassThroughAndVerification:
    CURRENT = (
        "# my config\r\n[agent]   # tuned\r\nctx_max_tokens = 1\r\n\r\n"
        '[providers.main]\r\ntype   =   "openai"\r\napi_key = \'sec:K\'\r\n'
        "[llm_error_handling]\r\nretry_timeout_seconds = 3"
    )

    def test_current_shape_bytes_are_returned_exactly(self, tmp_path: Path) -> None:
        assert mmc.suggest(self.CURRENT) == self.CURRENT
        (tmp_path / "config.toml").write_bytes(self.CURRENT.encode("utf-8"))
        proc = run_script(tmp_path)
        assert proc.returncode == 0 and proc.stderr == b""
        assert proc.stdout == self.CURRENT.encode("utf-8")

    @pytest.mark.parametrize(
        "corrupt",
        [
            lambda out: out + "\n[agent]\nx = 1\n",
            lambda out: out.replace('provider = "openai"', 'provider = "openai"', 1) + "\nstray = 1\n",
            lambda out: out.replace("request_timeout = 120", "request_timeout = 121", 1),
        ],
        ids=["duplicate-table", "stray-active-key", "changed-value"],
    )
    def test_unverifiable_edits_publish_nothing(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str], corrupt
    ) -> None:
        real = mmc._splice
        monkeypatch.setattr(mmc, "_splice", lambda text, edits: corrupt(real(text, edits)))
        monkeypatch.chdir(tmp_path)
        (tmp_path / "config.toml").write_text('[agent]\nname = "n"\n' + LEGACY_MINIMAL, encoding="utf-8")
        assert mmc.main([]) == 1
        captured = capsys.readouterr()
        assert captured.out == ""
        assert captured.err.startswith("migrate_model_config: ") and "Traceback" not in captured.err

    def test_edited_output_matches_intended_semantics(self) -> None:
        out = mmc.suggest(LEGACY_LAYOUT)
        doc = tomllib.loads(LEGACY_LAYOUT)
        intended, _ = mmc._transform(doc)
        assert same(tomllib.loads(out), intended)


class TestSensitiveOriginalsAndBoundaries:
    def test_sentinels_survive_only_as_retained_source_or_configuration_values(self) -> None:
        out = mmc.suggest(LEGACY_LAYOUT)
        in_block = False
        retained: list[str] = []
        for line in out.splitlines():
            if line.startswith("# --- BEGIN deprecated:"):
                in_block = True
                continue
            if line.startswith("# --- END deprecated:"):
                in_block = False
                continue
            if "SENTINEL" not in line:
                continue
            assert not line.startswith(mmc.NOTE_PREFIX), "generated explanation leaked a value"
            if in_block:
                retained.append(line)
            else:
                key, _, value = line.partition(" = ")
                assert key in ("api_key", "extraction_api_key") and value == '"sec:SENTINEL-KEY"', line
        assert '# api_key = "sec:SENTINEL-KEY"' in retained
        assert '#   default_model  = "gpt-4o" # pick SENTINEL-INLINE' in retained

    def test_source_preserving_run_has_no_side_effects(self, tmp_path: Path) -> None:
        cwd, reports = tmp_path / "cwd", tmp_path / "reports"
        cwd.mkdir()
        reports.mkdir()
        (cwd / "config.toml").write_text(LEGACY_LAYOUT, encoding="utf-8")
        populate_neighbours(cwd)
        before = snapshot(cwd)
        proc, report = run_guarded(cwd, reports)
        assert proc.returncode == 0 and proc.stderr == b""
        assert snapshot(cwd) == before
        assert {rel for rel, _ in report["cwd_opens"]} == {"config.toml"}
        assert not any(writing for _, writing in report["cwd_opens"])
        assert report["blocked"] == [] and not FORBIDDEN_IMPORTS & set(report["imports"])
        assert proc.stdout.decode("utf-8") == mmc.suggest(LEGACY_LAYOUT)

    def test_mapping_failure_is_value_free_and_publishes_nothing(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        def broken(text: str) -> list:
            raise mmc.MigrationError(mmc._MAPPING_ERROR)

        monkeypatch.setattr(mmc, "_scan", broken)
        monkeypatch.chdir(tmp_path)
        (tmp_path / "config.toml").write_text(LEGACY_LAYOUT, encoding="utf-8")
        assert mmc.main([]) == 1
        captured = capsys.readouterr()
        assert captured.out == "" and "SENTINEL" not in captured.err and "Traceback" not in captured.err


FIXTURES = Path(__file__).resolve().parent / "fixtures" / "model_config_helper"


class TestRealisticFixture:
    def source(self) -> str:
        return (FIXTURES / "legacy_realistic.toml").read_text(encoding="utf-8")

    def test_suggestion_matches_the_reviewed_expected_output_exactly(self) -> None:
        expected = (FIXTURES / "legacy_realistic.expected.toml").read_text(encoding="utf-8")
        assert mmc.suggest(self.source()) == expected

    def test_every_original_line_and_the_mcp_layout_survive(self) -> None:
        source = self.source()
        out = mmc.suggest(source)
        assert_preserved(source, out)
        mcp_source = source[source.index("# MCP servers"):]
        assert mcp_source in out  # verbatim, including [[mcp_servers]] headers and the commented example

    def test_active_values_and_current_validation(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        from config_schema import parse_config

        for name in ("EXAMPLE_BOT_TOKEN", "EXAMPLE_OLLAMA_KEY", "EXAMPLE_OPENAI_KEY"):
            monkeypatch.setenv(name, f"fake-{name.lower()}")
        parsed = tomllib.loads(mmc.suggest(self.source()))
        assert "models" not in parsed
        assert set(parsed["providers"]) == {"ollama", "openai"}
        assert parsed["providers"]["ollama"]["api_key"] == "env:EXAMPLE_OLLAMA_KEY"
        assert parsed["embeddings"]["base_url"] == "https://api.example-openai.test/v1"
        assert parsed["graph_memory"]["extraction_model"] == "example-chat:cloud"
        assert parsed["agent"]["max_retries"] == 3
        assert parsed["mcp_servers"][1]["oauth"]["scope"] == "read write"
        vault = tmp_path / "secrets.toml"
        vault.write_text(
            'EXAMPLE_MCP_TOKEN = "fake-mcp-token"\nEXAMPLE_OAUTH_SECRET = "fake-oauth-secret"\n',
            encoding="utf-8",
        )
        cfg = parse_config(parsed, vault_file=str(vault))
        assert cfg.providers["ollama"].base_url == "https://ollama.com"
        assert cfg.embeddings.unavailable_reason == ""
        assert cfg.graph_memory.enabled is True and cfg.graph_memory.extraction_provider == "ollama"


class TestLineEndingsEndToEnd:
    def test_crlf_legacy_file_keeps_crlf_everywhere(self, tmp_path: Path) -> None:
        source = (FIXTURES / "legacy_realistic.toml").read_text(encoding="utf-8").replace("\n", "\r\n")
        (tmp_path / "config.toml").write_bytes(source.encode("utf-8"))
        proc = run_script(tmp_path)
        assert proc.returncode == 0 and proc.stderr == b""
        out = proc.stdout.decode("utf-8")
        assert "\n" not in out.replace("\r\n", "")
        assert out.endswith("\r\n")
        assert out.replace("\r\n", "\n") == mmc.suggest(source.replace("\r\n", "\n"))


def assert_full_equality(text: str) -> str:
    """Suggest, then require whole-document type-strict equality with the intended migration."""
    out = mmc.suggest(text)
    intended, _ = mmc._transform(tomllib.loads(text))
    assert same(tomllib.loads(out), intended)
    return out


class TestOracleFindings:
    def test_sole_dotted_retry_timeout_keeps_intended_empty_table(self) -> None:
        out = assert_full_equality("llm_error_handling.retry_timeout_seconds = 2\n" + LEGACY_MINIMAL)
        assert tomllib.loads(out)["llm_error_handling"] == {}
        assert block(out, "llm_error_handling.retry_timeout_seconds") == ["# llm_error_handling.retry_timeout_seconds = 2"]

    def test_sole_dotted_unmatched_default_keeps_intended_empty_agent(self) -> None:
        out = assert_full_equality('agent.default_model = "nope"\n' + LEGACY_MINIMAL)
        assert tomllib.loads(out)["agent"] == {}

    def test_dropping_an_intended_empty_table_is_not_published(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        real = mmc._splice
        monkeypatch.setattr(
            mmc, "_splice", lambda text, edits: real(text, edits).replace("llm_error_handling = {}\n", "")
        )
        with pytest.raises(mmc.MigrationError):
            mmc.suggest("llm_error_handling.retry_timeout_seconds = 2\n" + LEGACY_MINIMAL)

    def test_deprecated_key_written_as_table_subtree_is_disabled_in_place(self) -> None:
        text = (
            '[agent]\nname = "n"\n\n'
            "[agent.fallback_model]\nnote = 'x'  # kept comment\n\n"
            "[agent.fallback_model.deep]\ny = 1\n\n"
            '[telegram]\nname = "bot"\n' + LEGACY_MINIMAL
        )
        out = assert_full_equality(text)
        assert block(out, "agent.fallback_model") == [
            "# [agent.fallback_model]", "# note = 'x'  # kept comment", "",
            "# [agent.fallback_model.deep]", "# y = 1",
        ]
        parsed = tomllib.loads(out)
        assert "fallback_model" not in parsed["agent"] and parsed["telegram"] == {"name": "bot"}
        assert_preserved(text, out)

    def test_table_and_inline_forms_of_a_deprecated_key_are_equivalent(self) -> None:
        table_form = "[agent]\nname = 'n'\n[agent.fallback_model]\nnote = 'x'\n" + LEGACY_MINIMAL
        inline_form = "[agent]\nname = 'n'\nfallback_model = {note = 'x'}\n" + LEGACY_MINIMAL
        assert tomllib.loads(mmc.suggest(table_form)) == tomllib.loads(mmc.suggest(inline_form))

    @pytest.mark.parametrize(
        ("section", "subtable"),
        [("embeddings", "[embeddings.extra]\nkeep = true\n"),
         ("graph_memory", "[graph_memory.opts]\ndepth = 2\n"),
         ("agent", "[agent.extra]\nz = 1\n")],
    )
    def test_implicit_section_gets_fields_locally_not_at_eof(self, section: str, subtable: str) -> None:
        text = subtable + '\n[telegram]\nname = "bot"\n' + LEGACY_MINIMAL
        out = assert_full_equality(text)
        lines = out.splitlines()
        assert out.count(f"[{section}]\n") == 1
        header = lines.index(f"[{section}]")
        assert header < lines.index(subtable.splitlines()[0]) < lines.index("[telegram]")
        assert_preserved(text, out)

    def test_implicit_agent_whose_only_content_is_deprecated(self) -> None:
        text = "[agent.fallback_model]\nnote = 'x'\n[telegram]\nname = 'bot'\n" + LEGACY_MINIMAL
        out = assert_full_equality(text)
        lines = out.splitlines()
        assert lines.index("[agent]") < lines.index("# [agent.fallback_model]") < lines.index("[telegram]")


def run_into(cwd: Path, target: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    """Run the helper with stdout appended to *target* (never truncating it)."""
    with open(target, "ab") as out:
        return subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            cwd=cwd, stdout=out, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, check=False,
        )


class TestStdoutSameFileGuard:
    def setup_input(self, tmp_path: Path) -> tuple[Path, bytes]:
        config = tmp_path / "config.toml"
        original = LEGACY_LAYOUT.encode("utf-8")
        config.write_bytes(original)
        return config, original

    @pytest.mark.parametrize("alias", ["direct", "hardlink", "symlink"])
    def test_stdout_aliasing_the_input_is_refused_without_writing(self, tmp_path: Path, alias: str) -> None:
        config, original = self.setup_input(tmp_path)
        target = config
        if alias == "hardlink":
            target = tmp_path / "linked.toml"
            os.link(config, target)
        elif alias == "symlink":
            target = tmp_path / "symlinked.toml"
            target.symlink_to(config)
        proc = run_into(tmp_path, target)
        assert proc.returncode == 1
        assert config.read_bytes() == original
        assert proc.stderr.startswith(b"migrate_model_config: ")
        assert b"SENTINEL" not in proc.stderr and str(tmp_path).encode() not in proc.stderr
        assert b"Traceback" not in proc.stderr

    def test_shell_truncating_redirect_is_reported_not_undone(self, tmp_path: Path) -> None:
        config, _ = self.setup_input(tmp_path)
        proc = subprocess.run(
            f'"{sys.executable}" "{SCRIPT}" > config.toml', shell=True, cwd=tmp_path,
            stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, check=False,
        )
        assert proc.returncode == 1
        assert config.read_bytes() == b""  # the shell truncated it before the helper started
        assert proc.stderr.startswith(b"migrate_model_config: ")

    def test_separate_output_file_and_usage_precedence(self, tmp_path: Path) -> None:
        config, original = self.setup_input(tmp_path)
        separate = tmp_path / "config.new.toml"
        proc = run_into(tmp_path, separate)
        assert proc.returncode == 0 and proc.stderr == b""
        assert separate.read_bytes().decode("utf-8") == mmc.suggest(LEGACY_LAYOUT)
        usage = run_into(tmp_path, config, "extra")
        assert usage.returncode == 2 and config.read_bytes() == original

    def test_missing_input_still_reports_read_failure(self, tmp_path: Path) -> None:
        proc = run_into(tmp_path, tmp_path / "out.toml")
        assert proc.returncode == 1 and b"cannot read" in proc.stderr

    def test_stdout_metadata_failure_is_a_fixed_safe_error(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        self.setup_input(tmp_path)
        monkeypatch.chdir(tmp_path)
        out_path = tmp_path / "out.toml"

        def failing_fstat(fd: int) -> os.stat_result:
            raise OSError(f"SENTINEL {tmp_path}")

        with open(out_path, "w", encoding="utf-8") as fake_stdout:
            monkeypatch.setattr(sys, "stdout", fake_stdout)
            monkeypatch.setattr(mmc.os, "fstat", failing_fstat)
            assert mmc.main([]) == 1
        err = capsys.readouterr().err
        assert err.startswith("migrate_model_config: ") and "SENTINEL" not in err and str(tmp_path) not in err
        assert out_path.read_bytes() == b""


def separated_after_group(out: str) -> None:
    """Every generated connection group is followed by a blank line before model notes/blocks."""
    lines = out.splitlines()
    for i, line in enumerate(lines):
        if line.startswith(mmc.NOTE_PREFIX + "[[models]]") or line == "# --- BEGIN deprecated: models ---":
            previous = lines[i - 1]
            if previous.startswith(("type =", "api_key =", "base_url =", "request_timeout =", "providers.")):
                raise AssertionError(f"no separator before line {i}")


class TestProviderGroupSpacing:
    def test_group_at_start_of_output_has_no_leading_blank_line(self) -> None:
        text = '[[models]]\nprovider = "openai"\nmodel = "m"\nbase_url = "https://x/v1"\n'
        out = assert_full_equality(text)
        assert out.startswith("[providers.openai]\n")
        separated_after_group(out)
        assert_preserved(text, out)

    @pytest.mark.parametrize(
        "text",
        [
            '[providers.openai]\napi_key = "k"\nbase_url = "https://x/v1"\n[[models]]\nprovider = "openai"\nmodel = "m"\n',
            '[providers]\nopenai = { api_key = "k", base_url = "https://x/v1" }\n[[models]]\nprovider = "openai"\nmodel = "m"\n',
            'providers.openai.api_key = "k"\nproviders.openai.base_url = "https://x/v1"\n'
            'models = [{ provider = "openai", model = "m" }]\nlater = 1\n',
        ],
        ids=["existing-table", "providers-inline", "root-dotted"],
    )
    def test_groups_are_separated_from_following_model_blocks(self, text: str) -> None:
        out = assert_full_equality(text)
        separated_after_group(out)
        assert_preserved(text, out)

    def test_existing_blank_lines_are_not_duplicated_or_trimmed_and_crlf_kept(self) -> None:
        text = '[providers.openai]\r\napi_key = "k"\r\nbase_url = "https://x/v1"\r\n\r\n[[models]]\r\nprovider = "openai"\r\nmodel = "m"'
        out = assert_full_equality(text)
        assert "\n" not in out.replace("\r\n", "") and not out.endswith("\n")
        assert "request_timeout = 120\r\n\r\n# migration: [[models]]" in out
        assert_preserved(text.replace("\r\n", "\n"), out.replace("\r\n", "\n"))


class TestMissingProviderGroupsSpacing:
    def test_consecutive_missing_provider_groups_have_single_separators(self) -> None:
        text = '[[models]]\nprovider = "google"\nmodel = "g"\n[[models]]\nprovider = "anthropic"\nmodel = "a"\n'
        out = assert_full_equality(text)
        head = out.split(mmc.NOTE_PREFIX + "[[models]]")[0]
        assert "\n\n\n" not in head and head.startswith("[providers.google]\n")
        assert head.endswith("request_timeout = 120\n\n")
        assert_preserved(text, out)


EMPTY_DEFAULT_NOTE = "remove this generated connection if unused, otherwise configure it before use"


class TestEmptyPreservedDefaultAccounts:
    MODEL = '[[models]]\nprovider = "openai"\nmodel = "m"\napi_key = "sec:SENTINEL-K"\nbase_url = "https://x/v1"\n'

    def test_blank_unused_default_is_kept_with_a_static_removal_hint(self) -> None:
        text = "[providers.anthropic]\nrequest_timeout = 30\n\n" + self.MODEL
        out = assert_full_equality(text)
        conns = tomllib.loads(out)["providers"]
        assert conns["anthropic"] == {
            "type": "anthropic", "api_key": "", "base_url": ANTHROPIC_URL, "request_timeout": 30,
        }
        note = section_notes(out, "[providers.anthropic]")
        assert "providers.anthropic" in note and EMPTY_DEFAULT_NOTE in note
        assert EMPTY_DEFAULT_NOTE not in section_notes(out, "[providers.openai]")
        assert "SENTINEL" not in only_comments(out)

    def test_blank_default_overridden_by_every_model_gets_the_hint_under_its_own_id(self) -> None:
        text = "[providers.openai]\n\n" + self.MODEL
        out = assert_full_equality(text)
        assert set(tomllib.loads(out)["providers"]) == {"openai", "openai-2"}
        assert EMPTY_DEFAULT_NOTE in section_notes(out, "[providers.openai-2]")
        assert EMPTY_DEFAULT_NOTE not in section_notes(out, "[providers.openai]")

    @pytest.mark.parametrize(
        "table",
        ['api_key = "sec:KEY"\n', 'base_url = "https://only-endpoint.test/v1"\n'],
        ids=["credential-only", "endpoint-only"],
    )
    def test_partially_configured_defaults_get_no_removal_hint(self, table: str) -> None:
        out = assert_full_equality("[providers.anthropic]\n" + table + "\n" + self.MODEL)
        assert EMPTY_DEFAULT_NOTE not in out

    def test_blank_default_shared_with_a_used_connection_gets_no_hint(self) -> None:
        text = '[providers.google]\n\n[[models]]\nprovider = "google"\nmodel = "g"\n'
        assert EMPTY_DEFAULT_NOTE not in assert_full_equality(text)
