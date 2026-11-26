## Context

The runtime rejects legacy model tables. This helper is an opt-in text generator, not a daemon compatibility path. The supported legacy baseline is `a4dd00c` (immediately before the provider catalog); reconstruct its raw-config behavior, not unused typed defaults.

Evidence: `a4dd00c:config_schema.py` `_normalize_models`, `_normalize_embeddings`, `resolve_model_id`; `llm_client.py:122–143`; `providers/openai_provider.py:249–283`; `providers/google_provider.py:303–338`; `graph_memory.py:1506–1529`; `main.py:194,601`. Current targets are `config_schema.py` provider/service validators. Existing TOML encoding in `scheduler.py:341–443` is a pattern, not a reason to import the scheduler.

ADR inventory/supersession review covers repository ADRs 0001–0049. Relevant live decisions: 0042 explicit auxiliary services; 0043 independent compaction threshold; 0044 no conversion compatibility; 0045 button-only selection; 0046 inert retired settings. Only 0044's blanket helper prohibition needs a narrow exception; no runtime inheritance is restored.

## Goals / Non-Goals

**Goals:** one script, no arguments, `./config.toml` input, stdout TOML suggestions, recoverable embeddings and graph settings made explicit, safe warning comments, fewer than 20 tasks.

**Non-Goals:** scheduler handling, installation/activation, file writes, network, environment/vault resolution, interactive choices, arbitrary historical configuration formats, exact formatting/comment preservation, guaranteed provider callability.

## Decisions

### 1. Small standalone boundary

Use existing TOML parsing (`tomllib`, with existing `tomli` fallback), pure transformation helpers and a local TOML serializer in `migrate_model_config.py`. No new dependencies or shared-framework extraction. Follow existing encoder patterns and support all TOML-parsed value types (including dates/times and nested arrays/tables). Reparse the rendered document before publishing it. Do not call production `parse_config`: it expands references, accesses vaults and rejects the input this script handles.

Assumption for the requested simple design: one lightweight ASCII container view is sufficient.

```text
[User] --> [Python helper] <-- reads -- [./config.toml]
                 |
                 +--> stdout: suggested TOML + comments
                 +--> stderr: safe fatal error only

No connection to daemon, scheduler, vault, environment resolver or provider.
```

- The helper is the only runnable unit; transform/serializer functions stay inside it.
- It reads the named input only and does not import startup or scheduler code.
- The user owns any shell redirection and subsequent adoption.

Reject extra arguments with a fixed usage error. Read, parse, validate structure, transform and serialize fully before writing stdout. Read/parse/shape/render failures return status 1 with fixed-label stderr and empty stdout; invalid invocation returns 2. Successful suggestions, including warnings, return 0.

### 2. Effective chat connections

Legacy input has a nonempty `[[models]]` array and provider defaults without `type`. Current input has no `models` key and all provider entries have `type`: serialize its semantic values unchanged, without legacy service reconstruction. Mixed legacy models/current typed providers, missing legacy model provider/model, malformed containers, or unsupported adapter names are structural errors. A current file with no providers is allowed as an unchanged suggestion. Do not recognize old `[llm]`-only layouts as current; refuse them.

For legacy models, provider-level `api_key` and `base_url` fill only absent fields, never explicit empty strings. Provider timeout fills an absent timeout; effective default is 120. Model overrides win. Work on raw strings: no interpolation, URL normalization or credential comparison after resolution.

Apply the endpoint rules below first, then group models by exact `(adapter, api_key source, final base_url, request_timeout)` values. Generate connection IDs in first-model order: adapter name for its first group, then `<adapter>-2`, `<adapter>-3` (for example `openai`, `openai-2`); equal tuples share one connection. Supported adapters: `openai`, `openrouter`, `anthropic`, `google`, `ollama`. Preserve unused provider-default accounts as additional connections using the same grouping rules. Never merge different literal reference strings merely because they might resolve to the same secret.

Legacy Google and Anthropic chat used hardcoded endpoints even when a base_url was supplied: materialize `https://generativelanguage.googleapis.com/v1beta` and `https://api.anthropic.com/v1` respectively, with a fixed warning when an ignored old endpoint is replaced. OpenAI/OpenRouter require their actual configured endpoint; do not invent one if missing. Old Ollama blank endpoints mean localhost (`a4dd00c:llm_client.py:164–169`): print `http://localhost:11434` plus a cloud-only incompatibility warning (current `config_schema.py:1179–1200`), never silently redirect credentials to the cloud.

Emit only `type`, `api_key`, `base_url`, `request_timeout` in generated connections. Explain removal of `[[models]]` fields `name`, `provider`, `model`, `max_tokens`, `temperature`, `top_p`, `vision`, `reasoning`, `aliases`, `context_window`, `max_retries`, `retry_delay`; connection fields have moved, selectors remain chosen through `/models`.

### 3. Reconstruct auxiliary services before removing models

Determine the old active model by exact upstream-ID match for nonempty `agent.default_model`; absent/empty uses the first model. Do not resolve this field through aliases: the old main client did not. An unmatched or reference-dependent default produces a warning and no invented active target; an unmatched literal default was already a legacy startup error, not a working fallback configuration. This can leave fields requiring that target unresolved, without preventing independent explicit settings from being copied.

| Service input | Reconstruction rule |
| --- | --- |
| No embeddings section | Copy the effective active model's adapter, credential source, endpoint and upstream ID, as the old raw client did; warn that the copied chat model still needs embedding support |
| Embeddings section present | Adapter defaults to `openai`; retain its explicit model (no fabricated `text-embedding-3-small` typed default) |
| Embeddings absent key/endpoint | First use a nonempty value from its matching old provider-default table (`openai` when provider omitted), but only if that key is absent; an explicit empty string blocks this step. Then empty/missing values fall back to active-model key/endpoint |
| Google embeddings | Use the historically hardcoded `https://generativelanguage.googleapis.com/v1beta`, keeping the model literal and key; explain replacing an ignored custom URL |
| Legacy non-native embedding adapters | Old runtime attempted OpenAI-compatible embedding (`a4dd00c:llm_client.py:579–593`); output `provider = "openai"` with the recovered endpoint/key/model and a warning that compatibility needs review |
| Graph selector | `extraction_model` or old default; exact upstream match, then case-insensitive name, then alias; first matching model in file order |
| Unresolved graph selector | Resolve old default the same way, then first model, exactly as legacy graph construction did; warn whenever a supplied selector was not honored |
| Graph extraction fields | Adapter type (not generated connection ID), effective key/endpoint and exact upstream ID from the resolved model |
| Graph absent/disabled | If legacy models provide a target, materialize explicit extraction settings even when disabled; retain enabled=false or omit enabled when originally absent (current default is false) |

Populate all four embeddings fields and all four graph `extraction_*` fields. Recover legacy hardcoded service endpoints rather than leaving avoidable placeholders. Preserve other graph options and unrelated sections. Credentials and endpoint strings remain opaque except the documented hardcoded-adapter behavior; reference-dependent routing receives warnings rather than environment/vault reads.

For truly unrecoverable fields, emit empty string and an adjacent field-path warning; do not substitute accounts/models or disable graph automatically. Such output is a reviewable suggestion, not a promise that optional services will start.

### 4. Removed settings and comments

| Legacy setting | Suggested output |
| --- | --- |
| agent.default_model/background_model/fallback_model/fallback_models | Remove after resolving services; comment that selection uses `/models` and fallback is gone |
| agent.ctx_max_tokens | Remove; preserve an existing compaction_threshold_tokens or leave it omitted (current default 60000), with changed-semantics guidance |
| Per-provider/per-model retries | Remove; preserve explicit agent.max_retries/retry_delay, otherwise copy effective old active-model values (defaults 5 and 2); warn that they are now agent-wide and differing old policies cannot all survive |
| agent.diagnose_empty_responses | Remove with fixed explanation |
| llm_error_handling.retry_timeout_seconds | Remove with fixed `/resume` guidance because current validation rejects it |
| Older unrelated obsolete fields | Preserve; generic historical cleanup is outside scope |

Retain unrelated semantic values, including nested MCP definitions, arrays, Unicode and TOML dates/times. Original comments/formatting are not preserved. Warning text identifies static section/field paths only: never echo rejected values, URLs, credentials, reference names, user-controlled model names or exception messages. Output configuration itself intentionally contains original credentials/references, so README must state that stdout is sensitive.

Warnings are ordinary TOML comments immediately before their affected section; document-wide warnings precede all content. Deterministic ordering makes repeated runs on identical input identical. No diagnostic chatter on successful stdout/stderr.

## Risks / Trade-offs

- [Suggestion may need edits] -> Comments mark real missing/unsupported settings; no deployability claim.
- [Secrets appear in printed configuration] -> Expected only in config values; safe comments/errors; recommend private review and a separate output file.
- [Legacy defaults are easy to misread] -> Pin tests to actual raw-runtime precedence, including empty versus absent values and graph alias resolution.
- [Redirection to input truncates it before execution] -> README explicitly forbids `> config.toml`; show `> config.new.toml`.
- [Broader historical schemas] -> Refuse unsupported structure rather than add compatibility machinery.

## Migration Plan

Ship the script and README guidance only. Users run it against a copy of the old file, inspect stdout or redirect to a separate file, then choose whether to adopt it and select a model using existing `/models` buttons. Removing the optional script rolls back this feature; it never changes stored config/state itself.

## Open Questions

No user-facing scope questions remain. ADR-0044 needs a new partial supersession for the helper exception; keep all daemon/scheduler prohibitions and ADR-0042/0045/0046 boundaries unchanged.
