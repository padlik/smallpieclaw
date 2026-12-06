## proposal Round 1 — 2026-12-05

### 🔴 Outstanding

- S-1: Trace shared admission and deferred ownership to a capability.
- S-2: Describe cross-alias rejection as a compatibility-visible change.
- S-3: Specify existing refusal guidance and include pre-dispatch reply failure in the delta scope.

## proposal Round 2 — 2026-12-06

### 🔴 Fixed

- S-1: Added `telegram-command-surface` to cover the shared session and sender-owned deferral.
- S-2: Named the observable extension of busy rejection across aliases.
- S-3: Named the existing refusal guidance and the pre-dispatch failure path.

No serious findings remain; proposal frozen.

## design Round 1 — 2026-12-06

### 🔴 Outstanding

- D-1: Identify the release and deferred-offer owner if a Telegram waiter is cancelled after dispatch.
- D-2: Preserve sender replacement when an earlier offer has already been detached for delivery.

## design Round 2 — 2026-12-06

### 🔴 Fixed

- D-1: Named the admitting coroutine as release owner and tracked completion through cancellation.
- D-2: Split latest unredeemed token tracking from pending offers.

### 🔴 Outstanding

- D-3: Protect awaited turn cleanup from repeated cancellation and guarantee synchronous gate release even if cleanup fails.

## design Round 3 — 2026-12-06

### 🔴 Fixed

- D-3: Protected turn end from waiter cancellation and required synchronous release in nested cleanup.

No serious findings remain; design frozen.

## specs Round 1 — 2026-12-06

### 🟡 Addressed

- Independent review confirmed all existing recovery guarantees were preserved. Made re-deferral, cancellation's busy outcome, and release after a failed reply explicit in scenarios.
- Strict CLI validation flagged a long added requirement; separated session admission from sender-owned deferral.

## specs Round 2 — 2026-12-06

No serious findings remain; both deltas frozen. Verify existing controller refusal wording and re-deferral replacement during apply.

## tasks Round 1 — 2026-12-06

### 🟡 Addressed

- Made the existing refusal, request trace separation, and scheduler-gate boundary explicit as evidence criteria. Named `README.md` and required focused red evidence for cancellation.

No serious findings remain; tasks and ADR manifest reviewed.

## Implementation and verification

- TDD red, slice 1: the focused resume files failed before the fix. At the paused announcement a second same-account resume was announced and dispatched rather than refused; after a failed “Processing” reply, the next request received `r-aaaa0001` instead of `None`.
- TDD red, slice 2: the focused deferral and session-command files failed before the shared gate was implemented. A second alias dispatched instead of deferring, cross-alias context commands were admitted, and a detached offer lost its sender's latest-token pointer.
- TDD red, slice 3: `.venv/bin/pytest tests/test_telegram_session_commands.py -q -o faulthandler_timeout=10 -k "cancel or cleanup_error"` failed 4 tests before the cancellation fix. Cancellation released the gate while worker or turn cleanup was still active and allowed a second context command to run.
- Implementation detail: the completion helper waits with `asyncio.wait` instead of `asyncio.shield`, preserving the same work across repeated waiter cancellation without an extra shield future reporting an unhandled exception.
- Final implementation check: `.venv/bin/python -m pytest -q` with the 16 files listed in `tasks.md` plus `tests/test_telegram_mode_selector.py`, `tests/test_telegram_models.py`, and `tests/test_turn_completion.py` returned 0 (639 passed). `ruff check .` (PATH executable), `.venv/bin/vulture . vulture_whitelist.py --min-confidence 80`, and `git diff --check` each returned 0. No VM-backed or live-service tests ran.
- The architecture, implementation, and risk panel approved with no required fixes. Formal verification mapped all 9 tasks and the recovery and Telegram command requirements to the implementation and regression tests.
- `openspec validate fix-resume-admission --type change --strict` initially returned 1 because the resume requirement exceeded 500 characters. After splitting the prose while retaining all 12 canonical scenarios in the modified block, the same command returned 0 (`Change 'fix-resume-admission' is valid`).
