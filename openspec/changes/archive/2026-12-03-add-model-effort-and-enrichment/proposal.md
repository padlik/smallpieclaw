## Why

Operators cannot adjust reasoning effort today, and provider inventories omit useful model capabilities. Dynamically enriching those inventories from models.dev enables model-specific effort choices without hardcoded model tables or capability probes.

## What Changes

- Add authenticated `/effort` for cloud-only Ollama and OpenAI-compatible requests. Ollama retains its existing official `https://ollama.com` origin restriction; local/self-hosted Ollama remains rejected. Default sends no override; advertised Ollama toggles encode booleans and named levels encode strings, while unsupported control types remain metadata only. Anthropic and Google effort encoding is deferred.
- Persist deliberate effort per configured connection and exact upstream ID. Restore it across model switches/restarts and snapshot it for all conversational runs and summaries; embeddings and graph extraction remain independent.
- Enrich all four supported adapters with limits, modalities, tool/reasoning/temperature support and reasoning controls, excluding pricing. Provider facts take precedence; supplement only unknown fields.
- Extend the closed provider-field allowlist with optional `[providers.<connection-id>].models_dev_provider`, a nonempty catalog-ID string. Identify the catalog from effective `base_url` unless overridden; require exact provider/model matching. Unrecognized catalog IDs and unknown or ambiguous identities produce undefined enrichment rather than network-dependent startup failure or guessing.
- Keep separate inventory and public-catalog caches, merged in memory. Fetch one public snapshot per existing models refresh; supplement failures retain last-good data and log a warning only.
- Preserve saved effort intent when refreshed controls are missing or no longer advertise that choice; new admissions then use effective default without rewriting the saved preference. Existing pins remain unchanged.
- Explicit resume and manual compression admit the current model/effort afresh; automatic summaries reuse their running pin. Existing recovery ownership and checkpoint safety are unchanged.
- Preserve advisory metadata, exact selectors, existing attempt/error handling and immutable run ownership. No parameter probes, implicit effort, altered-setting retries, model fallback, context-fit gates or new compaction policy.
- Explicitly revise the provider-only metadata policy (ADR-0040/ADR-0046) and replace the spec's prohibition on public supplementation, while retaining the merged `remove-openrouter-adapter` behavior. Provider discovery itself remains provider-only. This does not reintroduce an OpenRouter adapter.

## Capabilities

### New Capabilities

- `model-effort`: Dynamic selectable controls, durable per-model preference, immutable run settings and bounded Ollama/OpenAI request encoding.

### Modified Capabilities

- `provider-model-catalog`: Extend the provider-field allowlist, modify the no-public-supplement requirement/scenario, and introduce independent public metadata caching/refresh and effective merged advisory information.
- `telegram-command-surface`: Discoverable `/effort` alongside `/models`, without changing existing command visibility.
- `xdg-path-resolution`: Expose the additional independent public-cache and deliberate-effort leaves through the existing pure resolver and protection rules.

## Impact

- Configuration/schema/examples; registry/settings and composition root; provider context and Ollama/OpenAI request encoders; shared catalog presentation and Telegram handlers.
- Independent credential-free HTTPS access to models.dev; no new package dependency or paid inference probe is required.
- Backward-compatible loading of current provider inventory and model-selection files. New effort state must not automatically repair or overwrite corrupt model-selection state.
- Focused unit/transport/lifecycle tests, full existing static/test checks, README/architecture documentation and an ADR recording the policy change.
- Planning only: no implementation, commit, merge or archive is authorized by this proposal.
