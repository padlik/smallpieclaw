## Context

The composition root wires `ModelDiscovery`, `ModelCache`, `ModelPreference` and `ModelRegistry`; registry admission returns immutable `RunModel`. Provider discovery is currently the sole metadata source. Six existing metadata fields are advisory, model selection is independent of inventory membership, and ordinary requests omit optional generation parameters. The proposal adds one public enrichment source and one deliberate runtime setting without changing those ownership boundaries.

The complete ADR inventory/supersession graph was inspected before drafting. Relevant surviving decisions are ADR-0036/0041 (single immutable admission), ADR-0040 as partially amended by 0045/0046 (separate cache/selection and no supplementation), ADR-0042 (independent auxiliary inference), ADR-0043 (model-independent compaction and ordinary parameter omission), ADR-0045 (button-only model selection), ADR-0049 (fresh active-model resume) and ADR-0051 (protocol adapters, no OpenRouter adapter). Partial supersession does not retire unrelated clauses.

## Goals / Non-Goals

**Goals:** dynamically enrich every supported adapter; preserve provider facts; expose `/effort` for official-cloud Ollama and any `openai` connection with matched encodable controls; preserve default request bytes; remember choices per configured connection/model; keep the plan below 20 tasks.

**Non-Goals:** pricing, Anthropic/Google effort encoding, arbitrary body/header injection, numeric-budget UI, static model lists, local Ollama, background polling, bundled catalog snapshots, alias matching, capability probes, request gating, new caps/temperature policy, model-dependent compaction, auxiliary inference changes.

## Decisions

### 1. Keep sources separate and compose an effective view

Use an injected `ModelsDevCatalog` service (a proposed small module, not a new framework). Leave `ModelDiscovery.fetch()` and `models-cache.json` provider-only. Add `$XDG_CACHE_HOME/<agent>/models-dev-cache.json`, resolved through existing closed-XDG/private-home rules, for a normalized public snapshot plus schema version, successful-fetch time and optional ETag. Store only the fields below and public endpoint association data; discard prices, environment names, arbitrary bodies/headers and unknown fields. Neither this cache nor the provider cache stores resolved credentials, credential references or configured private URLs.

Minimal lightweight C4-inspired component view (proposed additions are marked `new`; all internal components run in the existing daemon):

```text
Operator --> Telegram /models, /effort --> ModelRegistry --> admitted RunModel
                                            |                    |
Provider APIs --> ModelDiscovery --> inventory cache             v
                                            |              LLMClient/adapters
models.dev --> ModelsDevCatalog (new) --> public cache             |
                                            |                    v
                                            +--> merged view   inference API
Effort preference file (new) <---------- ModelRegistry
```

- Provider inventory owns discovered candidates; the public catalog never adds candidates or selects a model.
- The merged immutable view supplies existing prompt/Telegram/tool consumers consistently, without overwriting provider records.
- Direct uncached selectors may still receive enrichment by their exact resolved provider/model; cache membership never gates admission.
- Runtime requests consume only their admitted pin; they never read either live cache.
- Alternatives: one combined source document couples schemas/failures; a persisted merged view loses source precedence. Neither is needed here.

### 2. Narrow dynamic schema and precedence

Read `https://models.dev/api.json`, currently a provider-keyed JSON object. Accept its explicit provider/model keys as matching identities, never display names or `canonical_model_id`. Decode individual known fields; absent/null values remain unknown, not false.

| models.dev field | Effective information |
| --- | --- |
| `limit.context`, `limit.input`, `limit.output` | Separate positive token limits; no inferred arithmetic |
| `modalities.input`, `modalities.output` | Validated modality lists; input image membership can fill unknown vision |
| `tool_call` | Tool support |
| `reasoning` | Reasoning support |
| `reasoning_options` | Discriminated toggle, named-effort list, token-budget bounds |
| `temperature` | Temperature support, display only |
| Provider `api` | Public endpoint association, not an inference destination |

Preserve all known provider values, including false and explicit modality lists; supplement only unknown corresponding fields. Keep source identity internally to merge correctly, without a new per-field provenance UI. Provider `reasoning=false` suppresses conflicting supplemental reasoning controls. Add modalities/temperature/controls to the effective metadata representation rather than broadening the inventory-cache schema. Public schema drift in one optional field invalidates that field, not unrelated models; malformed top-level data, an empty top-level catalog, or an over-budget response is a refresh failure. A successful valid catalog can remove providers/models/options.

No metadata value automatically enables/disables tools/images, changes sampling/output caps, or changes compaction thresholds.

#### Verified public reasoning-control contract

The published `api.json` shape was checked on 2026-12-01 against the live response and [upstream schema](https://github.com/anomalyco/models.dev/blob/dev/packages/core/src/schema.ts). `reasoning_options` is an optional array of additive, `type`-discriminated objects, not a single exclusive control:

| Source object | Normalized meaning |
| --- | --- |
| `{"type":"toggle"}` | Advertised boolean on/off control |
| `{"type":"effort","values":[...]}` | Advertised named effort strings |
| `{"type":"budget_tokens","min":...,"max":...}` | Advisory reasoning-token budget; either bound may be absent |

Known option objects accept only their listed keys. Ignore an unknown option type or malformed option independently; never discard valid sibling options or unrelated model fields. An absent/null/non-array `reasoning_options` is unknown; an empty array is known to advertise no caller controls. Normalize to immutable option values, preserving this distinction. Multiple valid objects are additive; deduplicate named values in source order and identical controls. Do not infer reasoning=true from controls or infer reasoning=false from their absence. Explicit reasoning=false suppresses all effective controls.

For effort values, accept strings that are not empty and not whitespace-only, without trimming, case folding or a hardcoded level enum. Ignore null, the upstream null sentinel `"null"`, non-string entries and the reserved `"default"` omission marker. An effort object requires an array; malformed entries do not invalidate valid sibling values. The named `"none"` remains an explicit string. Budget bounds must be finite JSON numbers (not booleans), with min >= -1, max >= 0 and min <= max when both exist; missing bounds are valid, invalid bounds discard that option. Budgets never become output caps or selectable settings.

Small checked-in fixtures must include toggle plus effort together, effort/null/default handling, an unbounded budget and malformed sibling options. For example, the verified Ollama Cloud `deepseek-v4.1-flash` entry advertises `[{"type":"toggle"},{"type":"effort","values":["low","high","max"]}]`, while the exact Cortecs model advertises only effort `["low","medium","high"]`. These are decoder fixtures, not runtime capability tables.

### 3. Resolve catalog identity without guessing

Add optional nonempty string `models_dev_provider` to `ProviderConfig` and the provider allowlist. It is a literal catalog identifier, not a URL or secret reference. Validate shape locally, not catalog existence; an unknown ID produces no enrichment.

Resolution order:

1. Explicit override, looked up exactly; never fall back if it is absent from the cached catalog.
2. Recognized official HTTPS endpoints, with exact host, effective port and one of the listed API-root paths.
3. Unique exact normalized URL match against non-templated public provider `api` entries.
4. Otherwise undefined. Never choose the first of several matches or search other providers by model name.

| Official host | Accepted root paths (optional trailing slash) | Catalog ID |
| --- | --- | --- |
| `api.openai.com` | empty, `/v1` | `openai` |
| `api.anthropic.com` | empty, `/v1` | `anthropic` |
| `generativelanguage.googleapis.com` | empty, `/v1beta`, `/v1beta/openai` | `google` |
| `ollama.com` | empty, `/api`, `/v1` | `ollama-cloud` |

These are endpoint identities, not static model/capability mappings, and do not relax existing adapter endpoint validation. Use the effective adapter endpoint when config omits `base_url`. Normalize URL scheme/host case, default HTTPS port and trailing slash only; retain meaningful path segments. Reject association from userinfo/query/fragment, insecure official lookalikes, subdomain substring matches, redirect destinations, and templates. Dynamic exact-match misses such as catalog root versus configured `/v1` use the explicit override instead of speculative normalization. Matching changes metadata only; no catalog URL or override reroutes inference.

### 4. Refresh once, retain last-good data, never block ordinary use

Load provider/public caches independently at startup. Existing bootstrap rules remain: startup refresh occurs only when existing inventory/selection rules require it; otherwise no extra startup network call. Each existing registry refresh invocation fetches one shared public snapshot, not one per model or connection, and refreshes configured providers independently. Refreshes can be serialized with a refresh-specific lock, while network I/O stays outside the selection/admission lock; no hot-reload generation/fingerprint mechanism is introduced.

Use a dedicated unauthenticated HTTPS client, fixed URL, no ambient authorization/cookies, no redirects, 15-second total cooperative deadline and 16-MiB decoded response/cache bound. Download the whole catalog and match locally; send no configured identities, endpoints, credentials or user data to models.dev. ETag conditional GET is allowed only with a valid cached snapshot; 304 retains the snapshot. Reject invalid content before atomic publication. Atomic temp-file/replace persistence is best-effort; a write failure still permits the new valid in-memory snapshot.

HTTP, decoding, cache-read and cache-write failures log a bounded sanitized warning only. A failed refresh retains last-good public data indefinitely, without user warning, stale UI, expiry cutoff, provider-status mutation or model/effort preference changes. Without data, supplemental fields stay undefined. Valid successful replacement removes old entries; running pins are unaffected.

### 5. Separate durable effort intent from cache and model selection

Keep the current one-key `model-selection.toml` format untouched. Add `$XDG_CONFIG_HOME/<agent>/model-effort.toml` through the same protected path resolver, holding a versioned map keyed by the existing canonical `<connection-id>/<exact-upstream-id>` selector. Keys use configured connection identity, not shared catalog identity, so separate accounts/proxies do not share preferences unintentionally. Typed preference values distinguish named effort, toggle-on and toggle-off; default removes that key.

Only deliberate authorized `/effort` changes write this file: validate the option for the current model, atomically persist the whole map before publishing it, then report success. Failure preserves prior file bytes and in-memory intent. Model selection never clears another model's effort. Missing file means every pair defaults. Invalid/unreadable effort file logs a warning, supplies effective default without changing model selection, is not automatically overwritten, and can be deliberately replaced by an authorized effort selection with a clear save confirmation. It does not repair corrupt model-selection state.

At admission, under the registry lock capture target, current preference and matched encodable controls together; credential resolution still occurs once outside that lock. Store effective effort and effective model metadata on the immutable `RunModel`. Unsupported adapter, unmatched model, missing controls, or a no-longer-advertised saved value means effective default, retaining saved intent unchanged. `/effort` distinguishes saved intent from effective default when they differ; the cache-failure path itself emits no user warning.

### 6. Narrow wire encoders, no request probes

| Preference/control | `openai` adapter | Official-cloud `ollama` adapter |
| --- | --- | --- |
| Default | Omit effort fields | Omit `think` |
| Named effort explicitly advertised | `reasoning_effort` = exact string | `think` = exact string |
| Advertised toggle on/off | No inferred encoding; not selectable | `think` = true/false |
| Token-budget-only or unknown control kind | Metadata only | Metadata only |

Treat catalog `default` as omission; ignore null/non-string effort values. A named `none` is an explicit advertised string, never invented as a synonym for toggle-off. Never collapse a named level into a guessed boolean or budget. Known selectable labels are derived from normalized metadata rather than a hardcoded model/level matrix. Boolean command/display choices are `toggle:on`/`toggle:off`, distinct from exact named `on`/`off` strings. Reserve the `toggle:` and `level:` command namespaces: a named string beginning with either prefix is represented as `level:<exact-string>`; all other named strings represent themselves. This escaping is presentation only, never part of a persisted named value or its wire encoding; typed commands and callbacks use the same typed-choice mapping.

Pass pinned settings through `ProviderContext`. Guard by the actual adapter, not merely reuse of OpenAI's builder: Google's native-tools path currently delegates to that builder and must not receive effort. Keep all existing text/JSON/native modes and transport/attempt hooks. Ollama 0.6.2 accepts only boolean/low/medium/high at SDK validation: omit `think` from SDK kwargs and inject the exact validated pinned boolean/string in the existing `_handle_ollama_transport_request` hook, after origin/auth/model/stream checks and before re-encoding body/content-length and existing attempt counting. Reject any conflicting SDK-serialized `think`; do not weaken pin validation, upgrade dependencies, or maintain model tables. Default leaves the field absent.

Provider rejection follows sanitized existing failure classification/attempt rules. No provider capability probes, semantic retries with removed/changed effort, parameter translation fallback or model fallback. Unrelated existing native-protocol compatibility behavior stays unchanged and must retain the same effort when a request mode changes.

All root/on-demand/plan/diagnostic/scheduled admissions use their target pair's preference, including explicit scheduled selectors. Automatic summaries reuse the existing pin; manual `/compress` and `/resume` admit current settings afresh. Graph-created pins and embedding clients remain default/independent.

### 7. Minimal Telegram interaction

Follow the designer's existing-`/models` pattern: bare `/effort` shows the exact active selector, saved/effective choice and a short “New runs only” note. A compact keyboard offers default, available named levels and separately advertised Ollama `toggle:on`/`toggle:off` choices. Also accept `/effort <choice>` as a thin convenience against exactly the same choices; typed values cannot change the model or inject a field. No `/variant` alias, new refresh command or general keyboard framework; refresh remains `/models`.

Default must remain selectable to clear a preference even when metadata is missing or the adapter has no nondefault encoding. When no public snapshot exists, explain that choices can be loaded by refreshing `/models`; do not trigger inference or a hidden refresh. No active model gives `/models` guidance without mutation. Reject invalid choices actionably; no normalization to a different effort. Opaque callback tokens are bounded by Telegram's 64-byte limit and bind principal, connection/model and existing model-selection revision. Recheck current target and advertised choice on use; stale/expired/wrong-principal callbacks mutate nothing. No new settings-revision framework is needed. Run the existing auth and command synchronization policies. Command/help/README registration all expose `/effort`; hidden commands stay hidden.

Choice parsing is an exact lookup in the currently rendered typed-choice map, never free prefix stripping: `level:foo` cannot alias named `foo`; named `level:foo` is rendered as `level:level:foo`. `default` is reserved for omission and is never a named choice. Callback payloads contain only opaque tokens, never choice strings, including arbitrarily long advertised strings.

## Risks / Trade-offs

- Catalog data can be inaccurate -> advisory display and provider validation; no claim of verified acceptance.
- Same model differs across hosts -> exact provider/model lookup, conservative endpoint resolution and explicit override.
- Public metadata failure or schema drift -> bounded independent cache and warning-only retention; no bundled static fallback.
- Durable preferences outlive catalog options -> preserve intent but show effective default; never rewrite on refresh.
- Extra files -> reuse existing atomic-write/path conventions; do not combine disposable data with deliberate intent.
- SDK restrictions or encoder reuse -> actual serialized-wire tests for Ollama first, then OpenAI and unaffected Google/Anthropic defaults.

## Migration Plan

Existing configuration, inventory cache and model-selection files remain valid and untouched. New optional override and two new managed files require resolver/private-home protection tests; no dependency installation or automatic migration. Update README/config example/architecture docs and policy ADR during apply. The completed `remove-openrouter-adapter` delta has not been archived: this proposal must use its merged four-adapter baseline, and its affected requirement blocks must be reconciled at later sync without resurrecting OpenRouter.

Rollback removes the new config option before using an older binary and leaves new files inert; no loss of existing model selection/inventory is required. Proposal artifacts must be committed and reach `main` before apply; this planning command does not commit, merge or implement.

## Open Questions

No unresolved product decisions. ADR-0040's no-supplement clause (preserved by ADR-0046), ADR-0036's generation-setting boundary and ADR-0043's omission rule need a narrow explicit effort exception; the ADR batch records it without rewriting historical records. Other clauses, particularly default omission, no fallback, model-independent compaction and independent auxiliary inference, remain in force.

The public API may evolve; retain a fixture of its supported normalized fields rather than depending on all catalog fields. Confirm installed SDK wire serialization in the focused Ollama task before enabling nondefault controls; no live paid probe is required.
