# Review log

## proposal Round 1 — 2026-12-01
### 🔴 Fixed
- None required.
### 🟡 Addressed
- Named the closed provider-field allowlist extension and non-network-dependent override validation.
- Explicitly identified the public-supplement prohibition being replaced and retained official-cloud-only Ollama validation.
- Made control encoding, missing-choice behavior, one-fetch refresh and fresh resume/compression admission explicit.
### 🔴 Outstanding

Reviewer verdict: PASS with should-fixes; all should-fixes addressed as clarifications. Proposal frozen.

Declarative follow-up: listed the existing `xdg-path-resolution` capability for the already-proposed additional managed leaves; no storage or behavior decision changed.

## design Round 1 — 2026-12-01
### 🔴 Fixed
- None required.
### 🟡 Addressed
- Explained `/models` refresh guidance when no public snapshot exists.
- Pinned Ollama injection after existing transport validation, before re-encoding/counting, with conflicting serialized values rejected.
- Reused the existing selection revision and current-choice validation instead of a new settings-revision counter.
### 🔴 Outstanding

Reviewer verdict: PASS with should-fixes; all addressed as clarifications. Design frozen.

## specs Round 1 — 2026-12-01
### 🔴 Fixed
- None required.
### 🟡 Addressed
- Clarified that refresh guidance still offers default when an active model exists without a public snapshot.
- Made explicit that effort saves do not increment the existing model-selection revision; valid concurrent saves serialize last-successful-write-wins.
### 🔴 Outstanding

Reviewer verdict: PASS with should-fixes; addressed as clarifications. Four delta specs frozen.

## adr Round 1 — 2026-12-01
### 🔴 Fixed
- None required.
### 🟡 Addressed
- Clarified that admission-time pinned effort does not supersede per-call override bans in ADR-0038/0039/0041.
- Limited source precedence to internal enrichment; explicitly excluded historical per-field labels, limit algebra, assumed budgets and capability gates.
### 🔴 Outstanding

Reviewer verdict: PASS with should-fixes; addressed within the new, current-batch ADR before freezing. Historical ADRs untouched. ADR batch frozen.

## tasks Round 1 — 2026-12-01
### 🔴 Fixed
- None required.
### 🟡 Addressed
- None required.
### 🔴 Outstanding

Reviewer verdict: PASS. Exactly 18 checkbox tasks cover every requirement, prioritize Ollama before OpenAI and preserve implementation/commit gates. Tasks frozen. Any later authorized planning commit must include both repository-level ADR-0052 files as well as this change directory.

## Validation repair — 2026-12-01

Initial strict validation failed because a MODIFIED requirement changed an existing scenario title. Restored `No public metadata request is made` explicitly scoped to provider discovery, alongside the separate registry-level enrichment scenario. This preserves existing scenario identity and the reviewed provider-only-discovery/public-enrichment boundary; no decision changed. Strict validation must be rerun before reporting readiness.

The next strict run had zero errors but rejected ten long-requirement warnings. Condensed those descriptions while preserving their obligations and added explicit scenarios for effort-state recovery and public transport/storage isolation. No rules were weakened and no requirement was removed. Repeat strict validation and focused spec review.

## specs Round 2 — 2026-12-01
### 🔴 Fixed
- Reviewer requested the already-agreed endpoint table and normalization safety rules be self-contained in the durable delta, not merely referenced through design. Added the exact table and matching/rejection scenarios.
### 🟡 Addressed
- None beyond the self-contained scenario detail.
### 🔴 Outstanding

Reviewer verdict: FAIL then PASS once those two declarative scenarios are added; both are now present. No decision changed, and all other obligations were confirmed intact. Re-run strict validation after this final spec edit.
