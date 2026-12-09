## Context

The synchronous MCP caller posts an enqueue callback to the shared MCP event loop and waits on a future. Timing out does not withdraw the callback or request. The per-server worker can therefore start stale work, and closing a session can report an active request as refused. ReAct and plan recovery can then continue without knowing whether the external operation took effect.

```text
Operator turn / scheduled run
        |
        +-- ReAct, directly or through an owned child / plan step
                    |
                    v
               MCP manager
                    |
                    v
        Per-server admission + deadline
                    |
         withdrawal wins? -- yes --> Not dispatched
                    |
                   no
                    v
         MCP SDK handoff --> External server
                    |
         definitive result wins? -- yes --> Normal handling
                    |
                   no
                    v
              May have run
                    |
                    v
        Workflow owner stops recovery
        and reports "verify before retrying"
```

## Goals / Non-Goals

**Goals:** Bound local MCP work and waiting; prevent expired dispatch; report only what is known; prevent automated replay within the owning workflow, including after a child or plan deadline.

**Non-Goals:** A wire-level deadline, remote cancellation, rollback, SDK retransmission changes, OAuth probe changes, protection across later independent runs or restarts, or a new configuration setting.

## Decisions

1. **Reserve before posting.** Keep one serial worker per server. Take a nonblocking, finite reservation before posting to the MCP loop. Count outstanding callbacks, queued requests, and active local SDK calls, not just live caller waits. A caller timeout does not free capacity while its callback, queue entry, or SDK await still exists. Return each reservation exactly once after local retirement, including scheduling failure, skipped work, and session teardown. Use an internal cap, with a small cap injectable in tests. A bounded `asyncio.Queue` alone would leave the cross-thread submission backlog unbounded.
2. **Use one request state and deadline.** Start one monotonic budget at request entry from the existing server timeout; queueing and the local SDK await consume the same budget. Under synchronized state, check deadline, cancellation, and wrapper admission immediately before committing SDK entry. Complete withdrawal or commit handoff, never both. Settle caller expiry, cancellation, closure, SDK failure, and definitive completion through the same transition; a late completion cannot replace a settled outcome. Close admission before retiring pending work; do not make closure depend on inserting a sentinel into a full data queue. Bound the SDK await locally using the remaining budget, without waiting for cancellation cleanup to return the caller's result and without releasing the active slot or starting the next SDK call before the local await retires. Do not equate settlement or retirement with remote completion.

   | Winning evidence | Outcome | Handling |
   | --- | --- | --- |
   | No SDK handoff: capacity, expiry, cancellation, unavailable/closing session, or authorization required before dispatch | Not dispatched, with reason | Preserve ordinary handling and existing `/mcp auth` guidance where applicable; no wrapper replay |
   | Definitive tool reply wins, including an explicit tool error | Report the reply | Preserve existing handling |
   | Handoff committed; deadline, cancellation, closure, or failure wins without a definitive tool reply | May have run | Stop workflow continuation; preserve authorization status and guidance if applicable, without weakening the stop |

3. **Record uncertainty at its source, not at result collection.** Attach a small thread-safe, in-memory state to the existing execution owner and pass the internal handle and cancellation signal through runtime/ReAct, manager and wrapper. Share it down owned branches only: a **turn-owned child** and plan steps/diagnostics inherit their workflow's handle; a **scheduled run** or a genuinely independent background run gets its own. Never infer ownership from a trace, result string, scheduling label, or model-authored field. Register the live request before loop submission and synchronously stamp uncertainty on settlement, before waking a caller. On cancellation or abandonment, resolve affected live requests against the same handoff state before an owner emits a terminal result: withdraw unsent requests, and latch uncertainty for unresolved dispatched requests. A wait that merely polls without cancelling or abandoning a child does not change request state. This avoids depending on a completed future, which an outer plan timeout can ignore.
4. **Gate recovery on the owner state.** Check the latch before another model call, plan dispatch/retry, tool dispatch, or diagnostic launch and before publishing the workflow result. Gate admission against latching, without holding locks across SDK/model calls, cleanup, waits, or callbacks. Discard actions from a model response already in flight if uncertainty wins; stop new work in that workflow and cooperatively cancel already-admitted branches under existing ownership rules. Do not roll back earlier effects or require unbounded child cleanup on the response path. Keep authoritative uncertainty ahead of generic timeout/cancellation text or recoverability; preserve normal trace, working-memory and native call/result bookkeeping. Return fixed failure guidance without consulting the model again: “The MCP call may have run. Verify external state before trying again.” Keep arguments and credentials out of that guidance. Deliver through the existing **operator turn** result or **job execution record** and existing notice policy. Keep normal retry and diagnostics for other failures. A text warning or `recoverable=false` alone cannot stop model-driven or plan-driven replay.

## Risks / Trade-offs

- **A stalled loop still delays retirement** -> Fail new admissions promptly while capacity is held; do not trade a bounded queue for unbounded callbacks. A caller deadline cannot prove SDK or server work stopped.
- **Cancellation or completion races can misclassify effects** -> Exercise both orders with barrier-controlled local SDK entry and completion. Assert actual invocation count, terminal classification, and reservation reuse; cover disable/replacement and late replies.
- **An outer plan timeout can lose the child's result** -> Test the production bridge and child ownership paths with the outcome absent from the returned future; assert no second MCP invocation, model continuation, retry, or diagnostic on uncertainty. Check independent runs, scheduled record/notice policy, and pre-dispatch cancellation.
- **Changes could conflict with ownership or OAuth** -> Keep supervision, construction and result ownership from ADR-0005/0007/0033; preserve native bookkeeping (ADR-0009), LLM request recovery (ADR-0035/0049), noninteractive OAuth (ADR-0030), and daemon shutdown accounting. Use no-VM local tests; they establish application guarantees, not remote cancellation.

## Migration Plan

No persisted data, configuration, or dependency migration. Document overload, local timeout, and the verify-before-retrying outcome in the MCP operator guidance. Rolling back reverts the safeguards without rewriting records.

## Open Questions

Choose the exact internal capacity and smallest handle interface during implementation; neither changes the public contract. No existing ADR needs to be superseded.
