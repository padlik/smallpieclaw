# ADR Review Manifest

- Status: completed
- Review date: 2026-12-22

## Review Summary

ADR review completed for this change. The user ratified ADR-0059 on 2026-12-22. No in-force ADR is superseded. ADR-0043's retained-tail rule is used unchanged.

## In-Force ADRs Reviewed

The supersession graph was built from every file in `adr/` (0001–0058). In-force context relevant to this change:

- ADR-0008: facade and handler package for built-in tools
- ADR-0009, as partially superseded by ADR-0035 and ADR-0047: native tool calling, shared retry state and canonical chat methods
- ADR-0027: confirmation signaling and the single grant ledger; fully supersedes ADR-0024
- ADR-0026: unified file access through PathPolicy
- ADR-0033: turn-owned versus scheduled executions
- ADR-0043, as partially superseded by ADR-0052: input counts and success-only summary compaction
- ADR-0049: durable recovery with active-model readmission
- ADR-0023, partially superseded by ADR-0057, and ADR-0057: lifecycle logging and correlation identifiers

## New Durable ADRs Created

- [`adr/0059-activate-skills-through-a-dedicated-run-scoped-tool.md`](../../../adr/0059-activate-skills-through-a-dedicated-run-scoped-tool.md) (Status: Accepted)

## Approved Design Defaults

- The reuse re-check rule (design D3).
- Separate `skill_load` grants and the confirmation wording (D8).
- Model-facing texts and the `format_skills` line (D6, D8, D9).
- `deferred` is an internal pending disposition; the closing lifecycle event records the final outcome.
- Moving the confirmation prompt to the start of the next step (D1).
- A full activation added after compaction can exceed the provider's context limit (D7).
