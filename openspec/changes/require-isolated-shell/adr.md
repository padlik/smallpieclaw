# ADR Review Manifest

- Status: completed
- Review date: 2026-12-04

## Review Summary

ADR review completed for this change. The no-fallback boundary replaces only the optional backend and inactive-confirmation fallback portions of ADR-0012. Existing mount, policy-integrity, and consent rules stay in force.

## In-Force ADRs Reviewed

- ADR-0008 — built-in façade and handler boundary.
- ADR-0012 — nsjail and confirmation, with the project mount scope already superseded by ADR-0016.
- ADR-0015 — nsjail policy outside the sandbox write scope.
- ADR-0016 — remaining project mount and scratch decisions, subject to later path policy decisions.
- ADR-0026 and ADR-0028 — frozen path policy and agent storage boundaries.
- ADR-0027 — standing consent rules and shell grant veto.
- ADR-0033 — separate turn-owned and scheduled execution.

## New Durable ADRs Created

- [ADR-0053: Require isolation for built-in shell](../../../adr/0053-require-isolation-for-built-in-shell.md).
