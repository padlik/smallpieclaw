## proposal Round 1 — 2026-11-26
### 🔴 Fixed
- None required; no serious findings.
### 🟡 Addressed
- Clarified unchanged daemon errors, all four explicit service fields, semantic rather than textual preservation, context-limit warning, and structural failures.
### 🔴 Outstanding

Proposal frozen after the passing review.

## design Round 1 — 2026-11-26
### 🔴 Fixed
- None required; no serious findings.
### 🟡 Addressed
- Group after hardcoded endpoint reconstruction; clarified absent/empty embedding precedence, already-invalid defaults, source evidence and connection ID example.
### 🔴 Outstanding

Design frozen after the passing review.

## specs and ADR Round 1 — 2026-11-26
### 🔴 Fixed
- None required; no serious findings.
### 🟡 Addressed
- Added examples for missing main/default routes, endpoint/account safety, mixed shapes, compatible embedding adapters and agent retry precedence.
- Clarified current-shape pass-through including leftover obsolete keys; restored canonical field notation.
### 🔴 Outstanding

Specs and ADR handoff frozen after the passing review.

## tasks Round 1 — 2026-11-26
### 🔴 Fixed
- None required; no serious findings.
### 🟡 Addressed
- Explicitly named graph fallback warnings and added the helper-then-daemon-rejection/no-state-change regression.
### 🔴 Outstanding

Tasks frozen after the passing review: 9 implementation tasks; no implementation performed.

## Validation formatting correction — 2026-11-26

Strict validation flagged seven requirement descriptions longer than 500 characters. Kept every detailed rule unchanged under explicit contract scenarios, with concise requirement summaries. Declarative formatting-only correction; no decisions or tasks changed. Revalidation required.

## Preservation update: proposal Round 1 — 2026-11-27
### Unfreeze
- User approved replacing semantic-only serialization with line-preserving, in-place annotated output. Proposal, design, specs and tasks were unfrozen in dependency order; only the proposal was edited in this batch.
- Revised exploration baseline: preserve original text and comments, comment deprecated settings in place inside explanatory header/footer blocks, group replacement connections at the original provider sections, retain existing reconstruction semantics and stdout-only safety boundaries.
### 🔴 Fixed
- None required; no serious findings.
### 🟡 Addressed
- Distinguish sensitive original text retained in commented blocks from newly generated explanations, which must never echo sensitive values.
- Deferred lexical preservation, multiline values, missing-section placement and marker rules to the design batch.
### 🔴 Outstanding

Proposal frozen after the passing update review. Design, specs and tasks remain unfrozen and await separate approval and review. Earlier verification evidence applies only to the prior implementation contract.

## Preservation update: design Round 1 — 2026-11-27
### 🔴 Fixed
- None required; no serious findings.
### 🟡 Addressed
- Reviewer requested correcting stale ADR wording and defining inline-table/dotted-key edits. User approved preserving and replacing inline assignments locally before the follow-up edits.
### 🔴 Outstanding

Design passed, with the two wording/coverage items carried into a focused second round before freezing.

## Preservation update: design Round 2 — 2026-11-27
### 🔴 Fixed
- None required; no serious findings.
### 🟡 Addressed
- Corrected the ADR inventory to 0001–0050 and described the existing ADR-0050 exception.
- Defined complete inline-assignment preservation/replacement and dotted-key sibling insertion in the same valid TOML context.
### 🔴 Outstanding

Design frozen after the passing focused re-review. Specs and tasks remain unfrozen; the user approved the model-config-helper specification revision for the next batch.

## Preservation update: specs Round 1 — 2026-11-27
### 🔴 Fixed
- None required; no serious findings.
### 🟡 Addressed
- Replaced semantic-only/current-shape wording with exact text preservation.
- Added requirements and scenarios for marked deprecation blocks, local provider/field placement, multiline/quoted/dotted/inline TOML, LF/CRLF and final-newline handling, inert original markers and active-semantic verification.
- Distinguished sensitive retained original source from value-free generated explanations.
### 🔴 Outstanding

Specs frozen after the passing update review. Provider-model-catalog and ADR artifacts remain unchanged because their runtime boundaries are unaffected. User approved the final tasks revision; only that batch is now being edited.

## Preservation update: tasks Round 1 — 2026-11-27
### 🔴 Fixed
- None required; no serious findings.
### 🟡 Addressed
- Kept only unchanged invocation/connection/service behavior completed; reopened cleanup, output, documentation and verification work affected by source preservation.
- Added explicit test-first coverage for lexical spans, logical ownership, marked deprecation, provider placement, local auxiliary edits, exact current-shape pass-through, sensitive retained text and a sanitized realistic fixture.
- Marked earlier validation as historical and required fresh checks without private fixture copies or dependency changes.
### 🔴 Outstanding

Tasks frozen after the passing update review: 15 total, 4 completed, 11 pending. All revised planning batches have passed. No implementation changes were made during this planning update; apply requires a separate user command and the revised proposal committed on main.
