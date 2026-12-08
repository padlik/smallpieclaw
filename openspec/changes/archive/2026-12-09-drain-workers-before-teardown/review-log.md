## proposal Round 1 — 2026-12-07
### 🟡 Addressed
- No blockers; proposal frozen. Carry the bounded supervisor and turn waits, unchanged graph-stop failure path, single overdue report, and repeat-stop idempotence into design/specs as applicable.
### 🔴 Outstanding
None.

## design Round 1 — 2026-12-07
### 🔴 Fixed
- Made Telegram ingress stop and transport teardown separate lifecycle stages; covered callbacks retain the bot and loop through drain, and unavailable startup delivery does not wait on a non-running loop.
### 🟡 Addressed
- Clarified signal ownership, repeated Ctrl-C, and the unchanged graph failure unwind.
### 🔴 Outstanding
- Telegram lifetime fix pending re-review.

## design Round 2 — 2026-12-07
### 🔴 Fixed
- Re-review confirmed the Telegram ingress, event-loop and delivery lifetime fix. Design frozen.
### 🟡 Addressed
- Carry forward bounded refusal when Telegram is unavailable, accounting for accepted sends, and the in-flight handler and send scenarios.
### 🔴 Outstanding
None.

## specs Round 1 — 2026-12-07
### 🟡 Addressed
- No blockers. Made the resource and lock gate, deadline origin, and ingress ordering explicit; added the ordinary-stop scheduler regression and clarified root cancellation, unexpected polling exit, and external hard termination. Specs frozen.
### 🔴 Outstanding
None.

## tasks Round 1 — 2026-12-07
### 🔴 Fixed
- Split oversized Telegram task into signal/lifecycle (2.1) and admission/cancellation (2.2).
### 🟡 Addressed
- Split scheduler and supervisor tasks; made terminal-but-cleaning lock retention, send-in-flight admission refusal, blocked-callback overdue, post-overdue teardown, and graph finite-stop assertions explicit; TDD wording for root integration; named the no-VM test allowlist, vulture whitelist handling, and private deadline seam.
### 🔴 Outstanding
None after round 2.

## tasks Round 2 — 2026-12-07
### 🔴 Fixed
- Re-review confirmed B1 and A1–A6 resolved. Tasks frozen.
### 🟡 Addressed
- Added graph-integration and fire-disposition tests to the validation allowlist; the graph-stop failure regression is in `tests/test_main.py`. The runner records actual new test filenames. Split 2.4 only if it overruns.
### 🔴 Outstanding
None.

## specs editorial — 2026-12-07
- `openspec validate --strict` flagged two requirements over 500 characters. Split them without changing normative content: transport lifetime moved to "Telegram transport outlives covered delivery"; overdue reporting moved to "An overdue drain is reported once". Scenarios unchanged; task mapping unchanged. Strict validation now passes.
