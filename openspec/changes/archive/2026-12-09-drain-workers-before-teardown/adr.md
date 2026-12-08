# ADR Review Manifest

- Status: completed
- Review date: 2026-12-07

## Review Summary

ADR review completed for this change. The daemon composes existing ownership boundaries instead of transferring work to a new owner. The new operator-visible overdue policy is recorded in the `daemon-shutdown` capability.

## In-Force ADRs Reviewed

- ADR-0005 and ADR-0033: supervisor-owned completion and the separate ownership of turns and scheduled runs.
- ADR-0007: construction remains distinct from supervision and daemon lifecycle.
- ADR-0012 (remaining clauses) and ADR-0053: preserve the isolation requirement and session scratch lifetime.
- ADR-0025: keep the structured logging sink available through producer shutdown.
- ADR-0039 (remaining clauses) and ADR-0042: preserve graph independence and its existing bounded drain before closure.

## New Durable ADRs Created

None. This change corrects lifetime coordination within existing component boundaries and specifies overdue behavior without introducing a major new architectural boundary or superseding an existing decision.
