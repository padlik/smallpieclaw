## Context

[`proposal.md`](proposal.md) restores checkpoint-bound recovery for the bot's one interactive session. `cmd_resume` currently checks a per-sender lock, awaits a Telegram reply, then puts the selected trace in `_pending_resume`. The task runner can defer the saved goal or exit before it consumes that trace. Per-sender locks also let authorized aliases enter the same controller concurrently.

[ADR-0033](../../../adr/0033-separate-turn-owned-and-scheduled-executions.md) separates **operator turns** from **scheduled runs**. [ADR-0049](../../../adr/0049-use-durable-recovery-with-active-model-readmission.md) keeps admission, validation and exact-snapshot retirement in recovery. This design changes neither decision.

## Goals / Non-Goals

**Goals:** Bind each selected checkpoint to its request; serialize shared interactive state; preserve sender-owned deferred controls and responsive `/stop` and confirmation callbacks.

**Non-Goals:** Separate alias sessions, changes to authorization or confirmation resolution, scheduling changes, new checkpoint or model policy, or a daemon shutdown redesign.

## Decisions

1. **Pass recovery intent with the request.** After authorization and the existing eligibility/selection logic, `cmd_resume` passes the selected trace and escaped announcement directly to the Telegram runner. The runner passes the trace as `resume_from` to the existing agent handler; ordinary text, captioned uploads and deferred Run carry no resume reference. Remove the per-sender stash rather than moving its write or pop. Do not substitute the historical checkpoint ID for the Telegram prompt registry's new request trace; the controller retains historical trace correlation for resumed execution.
2. **Reserve one shared session gate before any awaited turn setup or announcement on the selected execution path.** A busy `/resume` preserves its current reply (including when bare `/resume` would otherwise list); a selected busy request never enters the ordinary defer branch. A free gate is acquired without a yield between the free decision and reservation. `/reset` and `/compress` use the gate but keep their existing command behavior and busy text. `/stop` and tool-confirmation callbacks bypass it. Keep the gate in Telegram, not in the checkpoint store or controller, so session admission remains distinct from checkpoint ownership and model admission.

```mermaid
sequenceDiagram
    actor Operator as Authorized Telegram alias
    participant Command as Resume command
    participant Runner as Telegram runner and shared session gate
    participant Controller as Agent controller
    participant Store as Checkpoint store
    Operator->>Command: /resume or /resume N
    Command->>Runner: Check shared session busy state
    alt Session busy
        Command-->>Operator: Existing busy reply
    else Session free
        Command->>Store: List eligible checkpoints
        Store-->>Command: Filtered newest-first list
        opt Checkpoint selected
            Command->>Runner: Goal, selected trace, and announcement
            alt Final admission finds session occupied
                Runner-->>Operator: Existing busy reply, no deferral
            else Reservation acquired before awaited setup
                Runner-->>Operator: Resuming, then Processing
                alt Both replies succeed
                    Runner->>Controller: Run with explicit resume_from
                    Controller-->>Runner: Recovery result or existing refusal
                else Reply fails before dispatch
                    Note over Runner,Store: No worker dispatch or checkpoint mutation
                end
                Runner->>Runner: Finish cleanup and release session
            end
        end
    end
```

3. **Separate release from delivering deferred offers.** Track each sender’s latest unredeemed token separately from tokens awaiting an offer. While still owning the gate, detach the pending offer set without removing latest-token pointers or consuming payloads. Release before awaiting Telegram sends and route each offer via its original message. A newer deferral from the same sender invalidates the previous payload even if its offer is detached, in flight, or already delivered. Skip stale offers before sending; a stale button delivered during a send race cannot redeem the newer payload. Run/Discard removes a pointer only if it still names the redeemed token. A subsequent turn can queue offers without earlier cleanup consuming them; busy refusals never drain offers.
4. **Hold reservation until admitted work finishes.** The admitting Telegram coroutine owns the gate and pre-dispatch setup; failed or cancelled setup aborts without dispatch. After dispatch, put the actual worker wait, existing result delivery, and final progress, typing and prompt-record cleanup in a tracked completion task. The gate owner records waiter cancellation and continues to await the same shielded task, even on repeated cancellation. In `finally`, pair every completed `_begin_turn()` with one `_end_turn()` using the same shield-and-wait policy for awaited cleanup. A nested `finally` detaches offers and releases the gate synchronously, including after a cleanup error. Attempt best-effort offer delivery outside the gate; it can be interrupted, is not replayed, and a later deferral replaces the undelivered token. Re-raise recorded waiter cancellation after cleanup. Apply the same worker-wait rule to `/reset` and `/compress`, without adding turn accounting where it did not exist. This covers cancellation of the individual Telegram waiter, not daemon-wide teardown; `/stop` signaling is unchanged.

## Risks / Trade-offs

- Slow Telegram replies hold the reservation; this intentionally prevents a second alias from entering shared state during setup. Control callbacks remain independent.
- Notices and deferred controls are best effort; Telegram delivery failure does not carry execution intent forward. Test ordered handoffs with async barriers rather than sleeps.
- The announcement is an admission notice, not proof of recovery. The existing recovery path can still refuse a missing, invalid or inadmissible checkpoint or model.

## Migration Plan

No data or configuration migration. Deploy and roll back with the application version; rolling back reintroduces the known admission race.

## Open Questions

None. No in-force ADR requires supersession for this fix.
