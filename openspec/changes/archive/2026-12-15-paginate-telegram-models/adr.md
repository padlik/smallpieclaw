# ADR Review Manifest

- Status: completed
- Review date: 2026-12-15

## Review Summary

ADR review completed for this change. The change adds in-place catalog browsing, cache-aware opening, and explicit refresh for the Telegram `/models` message; these are Telegram-layer presentation and interaction concerns that rest on the existing catalog, cache, and selection architecture without altering any durable decision in force.

## In-Force ADRs Reviewed

- ADR-0034 — `adr/0034-provider-catalog-owns-model-metadata-and-selection.md`: catalog ownership of model identity and metadata; partially superseded by ADR-0040, whose retained clauses (single-model clients, no cross-model fallback, rejection of obsolete fallback settings) are untouched by this change.
- ADR-0040 — `adr/0040-separate-advisory-model-cache-from-deliberate-selection.md`: advisory disposable cache kept strictly separate from the deliberate selection preference; refresh still updates only the cache, and the split is unchanged.
- ADR-0041 — `adr/0041-admit-exact-chat-selectors-once-without-catalog-authority.md`: exact `connection-id/upstream-id` admission without catalog authority; navigation and refresh add no admission, validation, or selection path, so this ADR is untouched.
- ADR-0045 — `adr/0045-select-models-only-through-list-buttons.md`: selection only through candidate list buttons with opaque expiring tokens; pagination keeps button-only selection, token lifetime, and redemption rules unchanged, so this ADR is untouched.

- ADR-0052 — `adr/0052-enrich-advisory-models-with-explicit-pinned-effort.md`: public enrichment from models.dev remains part of the existing models refresh operation. Page navigation uses the captured snapshot and never fetches public metadata.

No in-force ADR addresses Telegram catalog pagination, navigation state, or refresh throttling, and no decision in this change supersedes any clause of the ADRs above.

## New Durable ADRs Created

- None - no major durable architectural decisions were introduced. Stable per-message catalog snapshots, expiring in-memory browse state, the per-provider 24-hour automatic-refresh rule, and the process-local 60-second automatic-attempt gate are tactical Telegram-interface behaviors scoped to this change; they introduce no new technology, boundary, or long-term contract and do not diverge from ADR-0040 or ADR-0045.
