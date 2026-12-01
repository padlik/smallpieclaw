# Explore brief: remove-openrouter-adapter

## Decision

Remove `openrouter` as an adapter type. OpenRouter is one of many OpenAI-compatible
services and is configured as `type = "openai"` with an explicit
`base_url = "https://openrouter.ai/api/v1"`. OpenAI and every compatible service get
one identical behaviour. No compatibility layer of any kind.

## Rejected alternatives

- **Deprecated alias** (`openrouter` silently mapped to `openai` + default URL) — keeps a vendor branch alive; contradicts the goal.
- **Targeted removal error / migration hint** — user: "no need to be gentle"; the generic unsupported-type error is enough.
- **Lenient catalog-cache read of `openrouter` rows** — user: "do not care about previous savings"; a cache with such a row is simply unusable until the next refresh.
- **Reading OpenRouter-style metadata in `openai` discovery** (`context_length`, `architecture.input_modalities`, `top_provider.max_completion_tokens`) — keeps OpenRouter's schema alive under another name; metadata is advisory/display-only.
- **Changing `migrate_model_config.py` / `model-config-helper` spec** — explicitly out of scope (user).

## Final adapter set (complete)

| Surface | Before | After |
|---|---|---|
| `[providers.<id>].type` | openai, openrouter, anthropic, google, ollama | openai, anthropic, google, ollama |
| `[embeddings].provider` (runtime) | openai, openrouter, google | openai, google |
| `[graph_memory].extraction_provider` | openai, openrouter, anthropic, google, ollama | openai, anthropic, google, ollama |
| catalog cache `providers.*.adapter` | openai, openrouter, anthropic, google, ollama | openai, anthropic, google, ollama |
| native-tool adapters | openai, openrouter, google, ollama | openai, google, ollama |

## Behaviour mapping for a former OpenRouter user (complete)

| Input | Result |
|---|---|
| `providers.X.type = "openrouter"` | startup ConfigError, generic "must be one of: openai, anthropic, google, ollama" |
| `embeddings.provider = "openrouter"` | embeddings unavailable (generic reason); graph memory therefore disabled |
| `graph_memory.extraction_provider = "openrouter"` | graph memory unavailable (generic reason) |
| cached catalog containing `adapter = "openrouter"` | whole cache treated as corrupt (existing unusable-cache notice) until a refresh rewrites it |
| `type = "openai"`, `base_url = https://openrouter.ai/api/v1` | identical to any OpenAI connection: Bearer auth, `.../chat/completions`, native tools, no optional generation fields, graph policy `max_completion_tokens`(+temperature for non-reasoning), single-page `GET .../models`, no metadata, embeddings `POST .../embeddings` |

## Cross-module data flow (unchanged shape, one adapter fewer)

`config_schema` (validates type) → `ProviderConfig` → `model_registry._adapter` (validate / route / cache filter) →
`ResolvedProviderConnection.adapter` → `model_discovery.fetch` (endpoint, pages, normalize) and `llm_client` (route, headers, graph policy);
`config_schema` (embeddings/graph types) → `embedding_client` / `graph_memory` prerequisites; `model_settings` codec validates cached adapter names.

## Out of scope

`migrate_model_config.py`, its tests, `openspec/specs/model-config-helper/spec.md`; archived changes; error-code allowlist contents.

## Open questions

None (all resolved in explore session).
