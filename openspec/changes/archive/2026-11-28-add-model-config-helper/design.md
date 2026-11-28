## Context

The runtime rejects legacy model tables. This helper is an opt-in text generator, not a daemon compatibility path. The supported legacy baseline is `a4dd00c` (immediately before the provider catalog); reconstruct its raw-config behavior, not unused typed defaults.

Evidence: `a4dd00c:config_schema.py` `_normalize_models`, `_normalize_embeddings`, `resolve_model_id`; `llm_client.py:122–143`; `providers/openai_provider.py:249–283`; `providers/google_provider.py:303–338`; `graph_memory.py:1506–1529`; `main.py:194,601`. Current targets are `config_schema.py` provider/service validators. Existing TOML encoding in `scheduler.py:341–443` is a pattern, not a reason to import the scheduler.

ADR inventory/supersession review covers repository ADRs 0001–0050. Relevant live decisions: 0042 explicit auxiliary services; 0043 independent compaction threshold; 0044 no runtime conversion compatibility; 0045 button-only selection; 0046 inert retired settings; 0050 the existing stdout-only helper exception to 0044. No new ADR exception or runtime inheritance is needed.

## Goals / Non-Goals

**Goals:** one script, no arguments, `./config.toml` input, stdout TOML suggestions that retain the original source layout and every original line, recoverable embeddings and graph settings made explicit, safe generated explanations, fewer than 20 tasks.

**Non-Goals:** scheduler handling, installation/activation, file writes, network, environment/vault resolution, interactive choices, arbitrary historical configuration formats, whole-file reformatting, guaranteed provider callability.

## Decisions

### 1. Small standalone boundary

Use existing TOML parsing (`tomllib`, with existing `tomli` fallback), pure semantic transformation helpers and a source-preserving edit planner/renderer in `migrate_model_config.py`. No new dependencies or shared-framework extraction. Keep the current inheritance and reconstruction decisions; change how their result is presented, not what active values they produce. A local encoder is used only for newly inserted values, never to rebuild untouched sections. Reparse the complete edited document and compare its active semantic values against the intended transformation before publishing it. Do not call production `parse_config`: it expands references, accesses vaults and rejects the input this script handles.

Assumption for the requested simple design: one lightweight ASCII container view is sufficient.

```text
[User] --> [Python helper] <-- reads -- [./config.toml]
                 |
                 +--> stdout: suggested TOML + comments
                 +--> stderr: safe fatal error only

No connection to daemon, scheduler, vault, environment resolver or provider.
```

- The helper is the only runnable unit; semantic transformation, source-span tracking, edit planning and rendering stay inside it.
- It reads the named input only and does not import startup or scheduler code.
- The user owns any shell redirection and subsequent adoption.

Reject extra arguments with a fixed usage error. Read, parse, validate structure, transform, plan edits, render and verify fully before writing stdout. Read/parse/shape/source-mapping/render failures return status 1 with fixed-label stderr and empty stdout; invalid invocation returns 2. Successful suggestions, including warnings, return 0.

### 2. Effective chat connections

Legacy input has a nonempty `[[models]]` array and provider defaults without `type`. Current input has no `models` key and all provider entries have `type`: return its original text unchanged, without reconstruction, cleanup, warning insertion or reformatting. Mixed legacy models/current typed providers, missing legacy model provider/model, malformed containers, or unsupported adapter names remain structural errors. A current file with no providers is allowed as an unchanged suggestion. Do not recognize old `[llm]`-only layouts as current; refuse them.

For legacy models, provider-level `api_key` and `base_url` fill only absent fields, never explicit empty strings. Provider timeout fills an absent timeout; effective default is 120. Model overrides win. Work on raw strings: no interpolation, URL normalization or credential comparison after resolution.

Apply the endpoint rules below first, then group models by exact `(adapter, api_key source, final base_url, request_timeout)` values. Generate connection IDs in first-model order: adapter name for its first group, then `<adapter>-2`, `<adapter>-3` (for example `openai`, `openai-2`); equal tuples share one connection. Supported adapters: `openai`, `openrouter`, `anthropic`, `google`, `ollama`. Preserve unused provider-default accounts as additional connections using the same grouping rules. Never merge different literal reference strings merely because they might resolve to the same secret.

Legacy Google and Anthropic chat used hardcoded endpoints even when a base_url was supplied: materialize `https://generativelanguage.googleapis.com/v1beta` and `https://api.anthropic.com/v1` respectively, with a fixed warning when an ignored old endpoint is replaced. OpenAI/OpenRouter require their actual configured endpoint; do not invent one if missing. Old Ollama blank endpoints mean localhost (`a4dd00c:llm_client.py:164–169`): print `http://localhost:11434` plus a cloud-only incompatibility warning (current `config_schema.py:1179–1200`), never silently redirect credentials to the cloud.

Emit only `type`, `api_key`, `base_url`, `request_timeout` in generated connections. Explain removal of `[[models]]` fields `name`, `provider`, `model`, `max_tokens`, `temperature`, `top_p`, `vision`, `reasoning`, `aliases`, `context_window`, `max_retries`, `retry_delay`; connection fields have moved, selectors remain chosen through `/models`.

### 3. Reconstruct auxiliary services before disabling models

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
| agent.default_model/background_model/fallback_model/fallback_models | Retain as commented statements after resolving services; explain that selection uses `/models` and fallback is gone |
| agent.ctx_max_tokens | Retain as a commented statement; preserve an existing compaction_threshold_tokens or leave it omitted (current default 60000), with changed-semantics guidance |
| Per-provider/per-model retries | Retain inside commented original provider/model blocks; preserve explicit agent.max_retries/retry_delay, otherwise copy effective old active-model values (defaults 5 and 2); warn that they are now agent-wide and differing old policies cannot all survive |
| agent.diagnose_empty_responses | Retain as a commented statement with fixed explanation |
| llm_error_handling.retry_timeout_seconds | Retain as a commented statement with fixed `/resume` guidance because current validation rejects it |
| Older unrelated obsolete fields | Preserve; generic historical cleanup is outside scope |

Retain unrelated text verbatim, including nested MCP definitions, arrays, Unicode, TOML dates/times, indentation, inline comments, commented-out examples and blank lines. Original source text deliberately retained inside deprecated blocks may include values, URLs, credentials, reference names and model names; that text is not a newly generated warning. Generated explanatory text identifies static section/field paths only and never echoes input values or exception messages. Output configuration, including its retained comments, is sensitive and README must state that explicitly.

Explanations are ordinary TOML comments beside the affected source block or field. Truly document-wide warnings precede all content without reordering any original line. The exact deprecation markers and placement rules are defined below. Deterministic ordering makes repeated runs on identical input identical. No diagnostic chatter on successful stdout/stderr.

### 5. Preserve source text and place replacements locally

The renderer maintains two views: the parsed document and intended migrated document for semantic decisions, and the original text with lexical source spans for edits. Scanning must distinguish actual assignments and table headers from lookalikes inside comments, basic/literal strings, multiline strings, arrays and inline tables. Resolve quoted and dotted keys and array-of-table ownership against the parsed structure; do not use line-only regular expressions as a TOML parser. A source span that cannot be mapped unambiguously fails safely before stdout, never falls back to whole-file serialization.

An edit plan contains only non-overlapping source spans to disable and insertions at known statement/table boundaries. Emit all original text in its original order. Unchanged text is copied exactly. For disabled statements, add `# ` at the start of each nonblank active source line, including continuation lines; existing standalone comment lines and blank lines remain unchanged. Keep the original text following the added prefix, including indentation and inline comments. Multiline values must be disabled as complete statements, not only at their first line.

Use fixed markers with static labels, for example:

```toml
# --- BEGIN deprecated: agent.default_model ---
# default_model  = "glm-5.3-flash:cloud" # original inline comment
# --- END deprecated: agent.default_model ---
```

Markers never include user-supplied table names, selectors, values or reference names. Use `providers` for original provider blocks and `models` for model blocks. Pre-existing marker-like comments are retained as ordinary source text and are never interpreted as instructions or trusted edit boundaries.

| Source location | Text-preserving output placement |
| --- | --- |
| Existing legacy `[providers.<provider_name>]` | Enclose the original provider table's deprecated statements/header in a commented block at that position, preserving interleaved original comments; immediately afterward insert all generated connections for that adapter, with only type, api_key, base_url and request_timeout active |
| Several effective accounts for one adapter | Keep every generated connection together at its original provider section; retain existing first-model connection-ID assignment and tuple deduplication, independent of physical output order |
| Adapter has no original provider section | Insert its generated connections before the first deprecated model block, in existing deterministic first-model order |
| Every legacy model block | Comment its header and owned statements in place, preserving its complete contents and comments; do not insert provider connections beside it when an original provider section exists |
| Unchanged agent, embeddings, graph or unrelated field | Copy verbatim, without normalizing quoting, indentation or inline comments |
| Deprecated agent/recovery statement | Retain the complete statement inside a marked commented block at its original location |
| Changed embeddings/graph field | Retain the old statement in a marked commented block, followed immediately by its active replacement |
| Relevant section expressed as an inline table | If editing any contained field is necessary, disable the complete original assignment in a marked block and immediately insert one completed replacement assignment valid in the same TOML context; preserve unrelated contained values and leave surrounding source untouched |
| Relevant section expressed through dotted keys | Map each declaration to its logical section; disable changed statements locally, place replacements beside them and add missing sibling dotted assignments in the same valid context without declaring a duplicate table |
| Missing field in an existing section | Insert within that logical section, after its existing owned statements and before the next table header; never accidentally attach it to a nested table |
| Entirely absent agent, embeddings or graph section | Append explicit generated sections in agent, embeddings, graph_memory order, omitting agent when no agent fields can be inferred |
| Unrelated MCP definitions, including nested env/oauth sections | Preserve every line in place, including `[[mcp_servers]]` headers, rather than converting arrays of tables to inline arrays |
| Current-shape input | Return the original text exactly, including original comments, line endings and final-newline state |

Retain existing LF/CRLF line terminators on copied source lines. Inserted lines use the first source line-ending style, or LF if none exists. Preserve whether the complete output has a final newline; when appending content after an unterminated original final line, add only the necessary separator before the insertion and leave the new final line unterminated as well. All original line content is still retained.

Quoted/dotted declarations and interleaved nested tables must be mapped by logical ownership, not assumed contiguous from one superficial header to the next. Insert active headers or dotted assignments only where TOML ownership remains correct. Reparse/equality verification rejects duplicate tables, stray active legacy keys or mistakenly reassigned fields before publication.

**Alternatives:** whole-file serialization is rejected because it destroys the requested source layout; regex-only rewriting is rejected because TOML multiline/quoted syntax makes it unsafe; adding a format-preserving dependency is not chosen because the approved no-new-dependency boundary remains. Keep the implementation local and test the lexical boundaries directly.

## Risks / Trade-offs

- [Suggestion may need edits] -> Comments mark real missing/unsupported settings; no deployability claim.
- [Secrets appear in printed configuration] -> Expected in retained original text and generated configuration values, never newly generated explanations/errors; recommend private review and a separate output file.
- [Secrets retained in deprecated comments] -> Preserve original text as requested, but distinguish it from safe generated explanations and explicitly warn that commented-out material is sensitive too.
- [Legacy defaults are easy to misread] -> Pin tests to actual raw-runtime precedence, including empty versus absent values and graph alias resolution.
- [Redirection to input truncates it before execution] -> README explicitly forbids `> config.toml`; show `> config.new.toml`.
- [Broader historical schemas] -> Refuse unsupported structure rather than add compatibility machinery.
- [Source-span or table-ownership mistakes] -> Test multiline values, quoted/dotted keys, nested arrays/tables, marker-like comments, mixed LF/CRLF and final-newline cases; require both text-preservation assertions and active-semantic equality before stdout.

## Migration Plan

Ship the script and README guidance only. Users run it against a copy of the old file, inspect stdout or redirect to a separate file, then choose whether to adopt it and select a model using existing `/models` buttons. Removing the optional script rolls back this feature; it never changes stored config/state itself.

## Open Questions

No user-facing scope questions remain for this approved preservation revision. ADR-0050 already provides the narrow helper exception to ADR-0044; no new ADR or changes to accepted ADRs are needed for output presentation. Keep all daemon/scheduler prohibitions and ADR-0042/0045/0046 boundaries unchanged. Prior verification covers only the previous semantic-only renderer; preservation implementation and validation must be revisited under the revised tasks.
