# ADR Review Manifest

- Status: completed
- Review date: 2026-12-09

## Review Summary

ADR review completed for this change. Workflow-owned uncertainty is a durable recovery boundary; request admission limits and the local state implementation stay in the design and specs.

## In-Force ADRs Reviewed

- ADR-0005, ADR-0006, ADR-0007 (remaining clauses), ADR-0033, ADR-0041: retain supervision, visibility, runtime construction, result ownership, and model admission boundaries.
- ADR-0009 (remaining clauses), ADR-0021 and ADR-0048 (remaining clauses), ADR-0035, ADR-0049: preserve native tool bookkeeping, logical model request retry, and explicit checkpoint recovery.
- ADR-0023, ADR-0025: preserve existing trace and lifecycle recording rather than making it the authority for MCP dispatch.
- ADR-0027: preserve operator consent behavior.
- ADR-0029, ADR-0030, ADR-0031: preserve MCP OAuth session policy and token handling.

## New Durable ADRs Created

- [ADR-0054 — Stop workflow recovery on uncertain MCP outcomes](../../../adr/0054-stop-workflow-recovery-on-uncertain-mcp-outcomes.md) (proposed; no supersession).
