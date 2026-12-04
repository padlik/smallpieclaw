## proposal Round 1 — 2026-12-04

### Outstanding

None. The proposal is frozen.

### Follow-up for design and specs

- Distinguish built-in registration from model tool offers.
- Cover headless/sub-agent callers and unsupported hosts explicitly.
- Preserve the shell-network toggle and SEC-01 handoff contracts.

## design Round 1 — 2026-12-04

### Outstanding

None. The design is frozen.

### Follow-up for specs and ADR

- Enumerate the startup readiness checks in the spec.
- Keep ADR-0012 supersession clause-scoped, preserving ADR-0016's prior mount-policy decision.

## specs Round 1 — 2026-12-04

### Outstanding

None. The spec deltas are frozen.

### Notes

- The adaptive resource example now matches the existing normative requirement and implementation; no consent policy changes.
- Retain the ADR-0011 historical relationship through the ADR-0012 supersession record.

## adr and tasks Round 1 — 2026-12-04

### Outstanding

None. The ADR and tasks passed review.

### Addressed

- Named the startup diagnostic and restart guidance assertions.
- Named the on-demand sub-agent execution path explicitly.

## specs Round 2 — 2026-12-04

### Outstanding

None. The revised spec deltas are frozen.

### Addressed

- OpenSpec 2.1 requires scenario names to survive `MODIFIED` deltas. Explicitly retired and replaced the two affected requirements instead of retaining obsolete fallback scenario names.
- Split replacement requirements by behavior to pass strict validation. The reviewer confirmed that the approved scope and behavior were preserved.
