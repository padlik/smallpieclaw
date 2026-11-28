# 0051-use-one-openai-compatible-adapter-for-compatible-services

## Status

accepted

## Date

2026-11-29

## Supersedes

None

## Context

Adapter types were mixed: most name a wire protocol (`openai`, `anthropic`, `google`, `ollama`), but `openrouter` named a vendor that speaks the OpenAI protocol. It carried its own routing, `links.next` discovery paging and vendor metadata parsing (`context_length`, `input_modalities`, `top_provider.max_completion_tokens`), plus matching embeddings, graph-extraction and catalog-cache surfaces. No in-force ADR mandates an `openrouter` adapter; the archived provider-model-catalog design ("OpenRouter: Retain catalog context and modality data") is a superseded change-local decision, and metadata is advisory under ADR-0034/ADR-0040.

## Considered Options

- Keep the `openrouter` adapter: retains a vendor branch and duplicate tests for no distinct protocol.
- Deprecated alias mapping `openrouter` to `openai` plus a default URL: keeps vendor knowledge alive and adds a compatibility layer contrary to ADR-0044.
- Read OpenRouter-style metadata inside `openai` discovery: keeps one vendor's schema alive under another name.
- Single `openai` adapter for every OpenAI-compatible service: chosen.

## Decision

Adapter types model wire protocols, not vendors. Every OpenAI-compatible service (OpenRouter, gateways, proxies) uses `type = "openai"` with an explicit `base_url` and gets identical behaviour. No vendor-specific adapter or vendor metadata parsing is added for a compatible protocol. The `openrouter` adapter is removed without compatibility (ADR-0044 precedent).

## Consequences

- Good: fewer adapter branches and tests; one behaviour for all compatible services; future gateways need no code.
- Bad: OpenRouter models lose discovered context, output and vision metadata and multi-page listing; existing `openrouter` configurations and caches break without a hint; an omitted `base_url` now targets api.openai.com.
- Follow-up: update docs to show OpenRouter as an example `base_url`; `migrate_model_config.py` may still suggest `type = "openrouter"` and needs a separate change.
