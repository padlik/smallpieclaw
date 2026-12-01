## Why

OpenRouter speaks the OpenAI wire protocol, yet it has its own adapter type with separate routing, discovery pagination and metadata parsing. OpenRouter is just one of many OpenAI-compatible services; a dedicated adapter adds code paths and tests without adding a distinct protocol. OpenAI and every compatible service (OpenRouter included) should have one identical behaviour.

## What Changes

- **BREAKING** Remove `openrouter` as an adapter type everywhere: `[providers.<id>].type`, `[embeddings].provider`, `[graph_memory].extraction_provider`, the native-tool adapter set, and adapter names in the persisted model-catalog cache. Supported adapters become `openai`, `anthropic`, `google`, and cloud-only `ollama` (runtime embeddings: `openai`, `google`; native tools: `openai`, `google`, `ollama`).
- OpenRouter is used as any other OpenAI-compatible service: `type = "openai"` with an explicit `base_url` (for example `https://openrouter.ai/api/v1`). It then behaves exactly like an OpenAI connection for chat, native tools, request fields, graph extraction, discovery and embeddings.
- **BREAKING** OpenRouter-specific discovery behaviour is removed: following `links.next` pages and reading `context_length`, `architecture.input_modalities` and `top_provider.max_completion_tokens`. OpenRouter models listed through an `openai` connection have unknown context, output and vision metadata, as OpenAI models already do.
- **BREAKING** No compatibility layer: a configuration still naming `openrouter` fails with the existing generic unsupported-type handling (startup error for providers; unavailable embeddings/graph memory for those sections). A cached catalog containing an `openrouter` adapter row is rejected as a whole as corrupt (existing unusable-cache notice) until the next refresh rewrites it. No migration hint, alias, or cache leniency is added.
- Documentation stops listing OpenRouter as a separate provider and shows it as an example of an OpenAI-compatible `base_url`.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `provider-model-catalog`: the supported adapter set no longer includes `openrouter`.
- `per-model-context-window`: the "optional adapters omit generation fields" scenario no longer lists `openrouter`.

## Impact

- Code: `config_schema.py`, `model_registry.py`, `model_settings.py`, `model_discovery.py`, `llm_client.py`, `embedding_client.py`; comment wording in `providers/_errors.py`.
- Tests: adapter parametrizations and OpenRouter-specific tests across the suite (discovery, request fields, run-model client, config schema messages, catalog codec fixtures).
- Docs: `README.md`, `config.toml.example`, `ARCHITECTURE.md`, `MEMORY.md`, `AGENTS.md`.
- Out of scope: `migrate_model_config.py`, its tests and the `model-config-helper` spec (it may still emit `type = "openrouter"` for legacy input, which the runtime now rejects); archived changes.
- Users: any existing `openrouter` configuration must be edited by hand to `type = "openai"` plus an explicit `base_url`.
