## proposal Round 1 — 2026-12-21
### 🔴 Outstanding
- The proposal and brief treated existing `file_read` path rewriting as undecided.
- The proposal did not explicitly rule out activation-marker or reuse side effects from `file_read`.

## proposal Round 2 — 2026-12-21
### 🔴 Fixed
- `file_read` keeps its existing authorization, output, and path rewriting; `skill_load` adds rewriting rooted at the registered skill directory.
- `file_read` neither activates a skill nor affects markers or reuse.

Review passed; proposal frozen.

## design Round 1 — 2026-12-21
### 🔴 Outstanding
- Deferred loading lacked a defined confirmation lifecycle; conversion, cleanup and grant separation needed clarification.

## design Round 2 — 2026-12-21
### 🔴 Fixed
- Deferred loading reuses the ordinary confirmation lifecycle; reuse requires intact activation in the outgoing representation.
- Existing compaction retention protects the pending result without an ADR-0043 exception. Cleanup and separate grant keys are specified.

Review passed. Carry missing-policy refusal and profile-specific denial semantics into the spec without changing the existing behavior.

## specs Round 1 — 2026-12-21
### 🔴 Outstanding
- Define grant creation and denial parity; align deferred cancellation logging with the baseline.

## specs Round 2 — 2026-12-21
### 🔴 Fixed
- Grant creation and denial parity passed re-review.
### 🔴 Outstanding
- Run cancellation still used the wrong closing event; separate grants contradicted the no-narrowing wording.

## specs Round 3 — 2026-12-22
### 🔴 Fixed
- Reviewer confirmed cancelled TOOL_END and non-cancelled TOOL_FAILED now match the baseline.
- Applied the reviewer's exact final wording correction: `skill_load` never widens read authorization. Separate grants remain required.

Spec batch passed subject to the wording correction above, now applied.

## ADR Round 1 — 2026-12-22
### 🔴 Outstanding
- The manifest and proposed ADR treated fully superseded ADR-0024 as active.

## ADR Round 2 — 2026-12-22
### 🔴 Fixed
- Manifest, ADR-0059 and design now cite ADR-0027 as the active confirmation and grant decision.

Review passed. ADR-0059 remains Proposed.

## tasks Round 1 — 2026-12-22
### 🔴 Outstanding
- The checklist omitted the Git gates for apply, commits, merges, and archive.

## tasks Round 2 — 2026-12-22
### 🔴 Fixed
- Added the Git gates. Reviewer confirmed the correction; requirement coverage and the no-VM allowlist had already passed.

Review passed. Apply still requires user decisions and explicit Git approval.

## User sign-off — 2026-12-22

The user ratified ADR-0059, the five design defaults, and the post-compaction
budget trade-off. The planning decision gate is satisfied. Git approval and
authorization to apply remain separate.
