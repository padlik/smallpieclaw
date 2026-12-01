# ADR Review Manifest

- Status: completed
- Review date: 2026-11-29

## Review Summary

ADR review completed for this change. One new repository-level ADR records that adapter types model wire protocols, not vendors.

## In-Force ADRs Reviewed

- ADR-0009 native tool calling (partially superseded by 0035, 0047): native-first dispatch survives; this change only removes `openrouter` from the runtime native-tool set.
- ADR-0034 provider catalog (partially superseded by 0040, 0041, 0042, 0044): credential isolation and single-model/no-fallback survive; authoritative metadata does not.
- ADR-0040 advisory model cache (partially superseded by 0045, 0046): advisory disposable cache survives; metadata loss is non-gating.
- ADR-0041 exact chat selectors: explicit selectors need no catalog membership.
- ADR-0042 independent auxiliary inference: embeddings/graph providers validated per section.
- ADR-0044 retire compatibility without conversion (partially superseded by 0050): no-conversion rule for the runtime survives; only the stdout helper is excepted.
- ADR-0050 stdout-only config suggestions: keeps `migrate_model_config.py` out of scope.

No in-force ADR mentions or mandates an `openrouter` adapter.

## New Durable ADRs Created

- `adr/0051-use-one-openai-compatible-adapter-for-compatible-services.md`
- `adr/0051-use-one-openai-compatible-adapter-for-compatible-services-glossary-reference.md`
