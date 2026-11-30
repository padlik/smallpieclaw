# 0052-enrich-advisory-models-with-explicit-pinned-effort

## Status

accepted, supersedes ADR-0040, ADR-0036 and ADR-0043 (partial; see Supersedes)

## Date

2026-12-01

## Supersedes

ADR-0040 (partial: permit public supplementation with internal source precedence only through an independent normalized public cache; retain provider-only inventory storage, advisory/no-capability-gate semantics, separate deliberate selection, exact admission and startup/bootstrap rules as amended by ADR-0045/0046). ADR-0034's per-field provenance labels, inferred `C`/`T`/`O` limit arithmetic, `ctx_max_tokens` assumed budget and vision/tool gates are not revived.

ADR-0036 and ADR-0043 (partial: permit only deliberately selected, adapter-encodable reasoning effort captured at admission; retain rejection/omission of ordinary max_tokens/temperature/top_p overrides, fixed graph policy, single-model/no-fallback ownership and model-independent compaction). ADR-0046's retirement of the old combined settings file is unchanged.

Effort is an admission-time, run-pinned setting, not a per-call override: the per-call generation-override bans restated by ADR-0038, ADR-0039 and ADR-0041 remain in force, and those records are not superseded.

## Context

Provider inventories do not expose enough model-specific reasoning controls. A static model-family table would require code changes as models evolve. The provider-only policy deliberately removed metadata as request authority, but that need not prevent independently cached advisory public information or explicit operator effort intent. Measured models.dev entries for identical model names differ across providers, requiring provider identity and exact upstream ID.

This record uses the repository's existing ADR style as requested. It records planning policy; implementation still requires an explicitly authorized apply after proposal publication.

## Considered Options

- Provider-only metadata or static model tables: insufficient controls or recurring code maintenance.
- Match model names across providers: ambiguous limits, modalities and reasoning controls.
- Persist a combined effective catalog and runtime preferences: couples independent sources, corrupt-cache handling and deliberate intent.
- Independent public enrichment plus explicit run-pinned effort (chosen): extra small stores, but preserves advisory inventory and request ownership.

## Decision

Fetch models.dev through the existing models-refresh operation and cache a normalized non-price public snapshot separately from provider inventory. Match explicit catalog identity or conservatively recognized effective endpoint, then exact upstream ID. An optional `models_dev_provider` override resolves custom/ambiguous connections without changing inference routing. Fill only unknown provider fields; public data never supplies candidate availability or gates ordinary requests. Failed public refresh logs a safe warning and retains usable data indefinitely.

Persist operator effort independently per configured connection/model; default omits the parameter. Only advertised controls that the actual adapter encodes can become effective, initially cloud-only Ollama and OpenAI-compatible requests. Missing/removed choices become effective default without rewriting saved intent. Every conversational execution snapshots effective settings at its existing single admission; automatic summaries reuse the pin, while manual compression/resume/new runners admit afresh. Provider rejection uses existing failure handling without changed-effort retries or model fallback. Embeddings and graph extraction remain independent.

## Consequences

- Good: new models/levels need metadata refresh rather than model-family code; default requests and provider inventory/selection file formats stay unchanged.
- Good: independent caches and immutable pins isolate outages, concurrent refresh and operator changes.
- Bad: contributor-maintained data may be inaccurate; exact matching may yield unknown metadata, and stale advertised options can still be rejected by providers.
- Follow-up: implement bounded credential-free fetch/cache, safe endpoint association, effective views, atomic deliberate preference storage and wire/lifecycle regressions in the authorized change. Do not revive the retired combined settings file, capability fit gates or vendor-specific compatible adapters.
