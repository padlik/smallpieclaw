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
