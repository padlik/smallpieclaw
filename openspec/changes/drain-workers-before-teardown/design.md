## Context

The scheduler joins its poller but not asynchronous dispatchers. The supervisor polls a presentation registry that can show a terminal status before callbacks or client close complete. Telegram can wait for handlers before the root begins cancellation; plan futures can outlive those handlers. None of those boundaries proves that shared dependencies are safe to close.

Lightweight component/flow sketch (proposed; one daemon process):

```text
Service manager/operator -- graceful stop --> Daemon lifecycle (holds PID lock)
                                                  |
                                       close admission / request cancel
                                                  |
                       Telegram root | Scheduler | Supervisor | Plan executor
                                                  |
                                       actual cleanup completion
                                                  v
                      Daemon teardown --> Telegram, conversation, scratch,
                                           shared services, logs
```

The service manager is outside the daemon; it may enforce a hard deadline. Components retain local lifecycle ownership (ADR-0005, ADR-0007 and ADR-0033); the root only coordinates. Existing graph isolation and bounded stop (live portions of ADR-0039/ADR-0042), isolated shell scratch (ADR-0012/ADR-0053) and SQLite logging (ADR-0025) remain intact.

## Goals / Non-Goals

**Goals:** Stop admitting work; cancel cooperatively where supported; account for covered work through cleanup; prevent dependent teardown or PID lock release while that work is live; report an overdue drain without treating it as success.

**Non-Goals:** A new timeout knob, a service-manager configuration change, an in-process forced exit, changes to turn cancellation policy, ARCH-02 remote MCP outcomes/retry, or ARCH-04 strategy-client lifetime.

## Decisions

1. **One sticky stop request, before Telegram drains.** Replace the root `sys.exit(0)` signal handler and do not install PTB's default stop signal handlers. Signal delivery only records and wakes the shutdown path; it does not run cleanup or acquire worker locks in the signal handler. Use PTB's explicit application/updater lifecycle so stopping ingress does not close the app, bot or loop. Check the sticky request during bootstrap and before starting polling, and unwind only stages that started; do not rely on `stop_running()` before the app is running. Reject queued updates that would start new work. Make root turn admission and cancellation registration race-safe, including work handed to an executor but not yet started. A repeated stop or unexpected polling exit converges on the same cleanup path.
2. **Track work locally through its last dependency use.** Admission and registration must be one atomic handoff, or registration must precede launch with rollback if launch fails. Never hold a lifecycle lock while joining, performing I/O, or running callbacks.

   | Owner | Track until |
   |---|---|
   | Telegram/root | Admitted update/turn and executor work, including cancellation cleanup, has returned |
   | Scheduler | Poller and all admitted cron, once and manual dispatch paths have returned, including after child handoff and any job state writes |
   | Supervisor | In-flight construction/rejection rollback and accepted-entry cleanup have completed, including queued terminalization, persistence, release, client close and finish callbacks |
   | Plan executor | Admitted step and diagnostic work, including futures detached by parent timeout/cancellation, has completed its own cleanup |

   Close all admission gates before waiting on any owner. Preserve scheduler overlap/pause/history semantics and the supervisor's queue-first, exactly-once terminal effects. Keep the supervisor's own started-worker wait bounded; the daemon separately waits on actual completion. The existing per-turn child drain window (currently 180 seconds) still releases that turn; it never retires the child from daemon accounting.
3. **Use a daemon deadline for visibility, not safety.** Start one internal monotonic deadline at the stop request, not after Telegram or synchronous cleanup returns. Observe it independently so a blocked handler or callback cannot hide overdue status. If it expires with work still live, warn once using fixed, non-sensitive text and keep admission closed, shared resources open and the PID lock held. Continue waiting for completion; a second signal does not escalate. Longer waits alone retain the race; raising at the deadline can release the lock; force exit can lose cleanup and persistence. The service manager can end the process externally, in which case graceful cleanup is not promised.
4. **Keep the Telegram transport alive through drain, then tear down once.** Stop the updater and drain admitted handlers while keeping the initialized bot and running event loop usable for scheduler and supervisor completion callbacks. Do not block the loop on synchronous owner waits. Allow completion sends while quiescing; if startup never made the transport usable, refuse unavailable delivery without waiting on that loop. Retire the Telegram application and bot only after covered send producers and their accepted sends are accounted for. Then persist the current conversation and clean up session scratch, and stop dependent services with the log sink last. Drain the graph writer before closing its store or worker-used dependencies. A graph stop failure follows the existing finite path: report and propagate failure, retain graph dependencies, and do not enter the successful shutdown tail or claim success. That existing path unwinds the root and releases its lock; the covered-worker overdue rule does not redefine graph stop failure.

## Risks / Trade-offs

- An uncooperative worker can keep the daemon quiescent until externally stopped. The overdue warning makes that state distinguishable from a successful exit.
- Telegram bootstrap and pending updates can race a signal. Test the supported lifecycle with barriers rather than assuming a polling signal callback runs in every stage.
- A new async path can bypass accounting. Keep admission/retirement beside the launch boundary and use completion barriers in integration tests.

## Migration Plan

No persisted data, configuration or deployment unit changes. Document overdue versus stopped, that repeat Ctrl-C does not force exit, and service-manager ownership of a hard stop. Rollback reverts the lifecycle change; there is no data migration to reverse.

## Open Questions

None blocking. The internal deadline is not a public timing guarantee; choose an implementation constant and a test seam without exposing an operator knob. No existing ADR requires supersession.
