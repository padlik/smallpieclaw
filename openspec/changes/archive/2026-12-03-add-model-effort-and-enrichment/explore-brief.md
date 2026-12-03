# Exploration brief

## Confirmed scope

Add `/effort` for cloud-only Ollama first and OpenAI-compatible requests second. Enrich all four adapters (`ollama`, `openai`, `anthropic`, `google`) from models.dev on the existing refresh path; no pricing. Initial/default effort omits the override. Remember deliberate effort per configured connection and exact upstream ID across restart/model switching; apply at admission to all conversational runs and summaries, not embeddings or graph extraction.

## Complete boundaries and mappings

| Dimension | Decision |
| --- | --- |
| Enriched fields | Context, input and output limits; input/output modalities; tool support; reasoning support and controls; temperature support. Provider values, including false, win; fill only unknown fields. |
| Catalog identity | Optional `models_dev_provider` override, else effective `base_url` recognition; exact models.dev provider plus exact upstream ID; unknown/ambiguous means no supplement. |
| Official identities | OpenAI -> `openai`; Anthropic -> `anthropic`; Google -> `google`; Ollama Cloud -> `ollama-cloud`. Compatible services use their catalog endpoint identity, not adapter identity. |
| Model matching | Exact ID only; no canonical/fuzzy fallback, suffix stripping, or cross-provider search. |
| Controls | `default` -> omission; advertised named effort -> OpenAI `reasoning_effort` / native Ollama `think` string; Ollama toggle -> explicit on/off booleans. Unsupported control types remain metadata, not selectable wire settings. |
| Missing controls | Effective default, no guessed option; preserve saved intent without automatically rewriting it. A removed saved choice likewise becomes ineffective for new admissions. |
| Refresh failure | Keep last-good supplement indefinitely; log warning only; no user notice, expiry, provider-status change, or admission failure. |
| Cache layout | Separate provider inventory and public supplement caches; merged immutable view in memory. |
| Runtime policy | Advisory metadata only: no fit gates, request-cap/temperature policy, model-dependent compaction, capability probes, changed-setting retry, or model fallback. |

## Data flow and rejected alternatives

Composition root injects a credential-free catalog client/cache into registry refresh; fetch one public snapshot per refresh, independently of provider discovery. Resolve connection/catalog identity and merge locally into views. Deliberate effort is saved atomically before publication; admission snapshots effective controls/effort with the target into `RunModel`, passed by `LLMClient`/`ProviderContext` to encoders. Automatic summaries reuse the pin; manual compression/resume/new runners admit afresh. Model/effort changes and refresh never mutate an existing pin.

Rejected: static model tables (user requirement); provider-only effort discovery (insufficient metadata); model-name-only matching (measured provider disagreements); combined persisted effective models (source coupling); all-provider effort support and generic request injection (out of scope). Existing provider-only supplementation policy must be explicitly superseded.

## Remaining design details

No unresolved product questions. Design must fix endpoint normalization/collision rules, narrow public schema and bounded cache I/O, safe Telegram interaction, and transactional effort storage without changing legacy model-selection semantics. Prefer fewer than 20 focused test-first implementation tasks.
