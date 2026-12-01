## Context

OpenRouter speaks the OpenAI wire protocol but has its own adapter type, threaded through several modules: validation in `config_schema.py`, adapter validation/routing/cache filtering in `model_registry.py`, discovery paging and metadata parsing in `model_discovery.py`, route/headers/graph policy in `llm_client.py`, the embeddings provider in `embedding_client.py`, and adapter-name validation in the `model_settings.py` catalog cache codec. See the proposal for motivation. The explore brief fixed the full adapter set and behaviour mapping; this design records how the removal is shaped.

Prior decisions relied on (all in force; none names `openrouter`):
- ADR-0009 (native tool calling): the native-tool adapter set simply shrinks to `openai`, `google`, `ollama`.
- ADR-0034 (provider catalog owns model metadata; partially superseded by 0040/0042/0044) and ADR-0040 (advisory model cache): metadata is advisory/display-only, so losing OpenRouter metadata does not break selection or admission.
- ADR-0042 (auxiliary inference configured independently): embeddings and graph extraction providers are validated on their own, so each section is narrowed independently.
- ADR-0044 (retire compatibility without conversion): the "no alias, hint, leniency or migration" stance follows the precedent of ADR-0044.

No ADR is contradicted. The archived `openspec/changes/archive/2026-11-17-provider-model-catalog/design.md` (~line 59, "OpenRouter: Retain catalog context and modality data") is a superseded decision and is explicitly reversed here.

## Goals / Non-Goals

**Goals:**
- `openrouter` is an unsupported adapter on every surface: providers `type`, `[embeddings].provider`, `[graph_memory].extraction_provider`, catalog-cache adapter names, native-tool set.
- Supported: `openai`, `anthropic`, `google`, cloud-only `ollama`; runtime embeddings `openai`, `google`.
- OpenRouter used as `type = "openai"` plus explicit `base_url` behaves identically to OpenAI: Bearer auth, `.../chat/completions` route rule, native tools, no optional generation fields, graph policy `max_completion_tokens` (+ temperature for non-reasoning), single-page `GET .../models` with no metadata, embeddings `POST <base>/embeddings`.

**Non-Goals:**
- Any compatibility layer: alias, targeted error, migration hint, lenient cache read.
- Changing `migrate_model_config.py`, its tests, the `model-config-helper` spec, archived changes, or error-code allowlist contents.
- Preserving `links.next` paging or OpenRouter metadata.

## Decisions

Component view (format ASCII, rigor lightweight C4-inspired, chosen by orchestrator):

```
+--------------------- agent process ---------------------+
|                                                         |
|  +---------------+  type  +----------------------+      |
|  | config_schema |------->| model_registry       |      |
|  | (providers,   |        | _adapter: validate,  |      |
|  |  embeddings,  |        | route, cache filter  |      |
|  |  graph_memory |        | [x] openrouter       |      |
|  |  adapter type)|        +----------------------+      |
|  +---------------+          |                  |         |
|    |        |               v                  v         |
|    |        |      +-----------------+  +-------------+  |
|    |        |      | model_discovery |  | llm_client  |  |
|    |        |      | endpoint, pages,|  | route,      |  |
|    |        |      | normalize       |  | headers,    |  |
|    |        |      | [x] links.next, |  | graph policy|  |
|    |        |      |  metadata       |  | [x] openrouter|  |
|    |        |      +-----------------+  +-------------+  |
|    v        v                 |                |         |
|  +------------------+ +--------------+         |         |
|  | embedding_client | | graph_memory |         |         |
|  | [x] openrouter   | | prerequisites|         |         |
|  +------------------+ +--------------+         |         |
|           |                                    |         |
|  +----------------+  catalog cache codec       |         |
|  | model_settings |  validates adapter names   |         |
|  | [x] openrouter |  (rejects unknown rows)    |         |
|  +----------------+                            |         |
+------------|-----------------|-----------------|--------+
             v                 v                 v
   +--------------------------------------------------+
   | OpenAI-compatible services: OpenAI, OpenRouter,  |
   | other gateways -- reached only via `openai` path |
   +--------------------------------------------------+
```

`[x]` marks the removed `openrouter` branches.

- Boundaries: `config_schema` owns type validation per section (ADR-0042); `model_registry._adapter` is the single resolved-adapter gate feeding discovery and the client; `model_settings` only guards cache integrity.
- Responsibilities: discovery and client routing key off the adapter value alone; with `openrouter` gone, no URL/host sniffing is introduced.
- Assumptions: data flow shape is unchanged, just one adapter fewer; external gateways differ only by `base_url`.

**D1. Hard removal of the adapter value everywhere.** Delete `openrouter` from each allowed-set and every branch, rather than keeping it as an alias. Alternatives: deprecated alias to `openai` + default URL (keeps a vendor branch alive, contradicts the goal); targeted removal error/migration hint (user: no need to be gentle; generic error suffices).

**D2. Rely on existing generic failure paths.** Providers: startup `ConfigError` "must be one of: openai, anthropic, google, ollama". Embeddings: unavailable with the generic reason, so graph memory is disabled. Graph extraction provider: graph memory unavailable (generic reason). Alternative: dedicated messages per surface (rejected, same reasoning as D1; ADR-0044).

**D3. Unknown cached adapter rejects the whole cache.** A catalog cache containing an `openrouter` row is treated as corrupt via the existing unusable-cache notice until a refresh rewrites it. Alternative: skip/lenient-read the row (user: previous cache contents do not matter; adds code for a transient state). Cache is advisory (ADR-0040), so loss is harmless.

**D4. Discovery for `openai` is single-page with no metadata.** Remove `links.next` following and reading of `context_length`, `architecture.input_modalities`, `top_provider.max_completion_tokens`; also remove the openrouter default origin/path entries (`model_discovery.py:407,412`) and the openrouter endpoint-prefix rules (`:423-425`). Alternative: read OpenRouter-style metadata inside `openai` discovery (keeps OpenRouter's schema alive under another name; metadata is advisory per ADR-0034/0040).

**D5. Leave `migrate_model_config.py` untouched.** It may still emit `type = "openrouter"` for legacy input, which the runtime now rejects. Alternative: update helper and spec (explicitly out of scope per user).

**D6. Specs and docs follow behaviour.** Modify `provider-model-catalog` (adapter set) and `per-model-context-window` (optional-adapters scenario); docs present OpenRouter as an example OpenAI-compatible `base_url`. Tests drop OpenRouter-specific cases and adapter parametrizations.

## Risks / Trade-offs

- Existing `openrouter` configs fail at startup -> BREAKING noted in proposal; fix is a one-line manual edit (see Migration Plan).
- OpenRouter models lose context/output/vision metadata and multi-page listing -> accepted; same as OpenAI today; metadata is advisory (ADR-0040) and explicit selection still works.
- Large OpenRouter model lists beyond the first page are not shown -> accepted; users select exact model ids (ADR-0041 exact selectors).
- `migrate_model_config.py` can emit configs the runtime rejects -> accepted, out of scope; follow-up change if wanted.
- [Forgetting `base_url` routes an `openai` connection to api.openai.com (the OpenRouter defaults at `llm_client.py:64` / `model_discovery.py:407` are removed)] -> docs and migration step always show an explicit `base_url`.
- Stale cache triggers a corrupt-cache notice once -> next refresh rewrites it.

## Migration Plan

1. Users edit config by hand: `[providers.<id>]` `type = "openai"`, `base_url = "https://openrouter.ai/api/v1"`; `[embeddings]` `provider = "openai"`, `base_url = ...`; `[graph_memory]` `extraction_provider = "openai"`, `extraction_base_url = ...`.
2. A stale catalog cache self-heals on the next refresh.
3. Rollback: revert the commit.

## Open Questions

None. No in-force ADR names `openrouter`, so no supersession is needed.
