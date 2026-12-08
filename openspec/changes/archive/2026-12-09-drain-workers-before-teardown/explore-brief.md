## ARCH-03 — exploration brief

The daemon currently waits for the scheduler loop but not its dispatchers, and the supervisor treats registry status as completion even though cleanup may still be running. Telegram drains handlers before the outer `finally`; plan work can outlive its parent. The PID lock must outlive the covered workers as well as their dependencies.

| Phase | Admission | Resources and PID lock |
|---|---|---|
| Running | Normal | Open/held |
| Draining | Closed to new work; accepted work cancelled cooperatively where supported | Open/held |
| Overdue | Still closed; report overdue once and continue waiting | Open/held |
| Drained | Still closed | Save conversation, remove scratch, close shared services, drain logging last; release lock on exit |

Flow: process stop request → daemon coordinator → Telegram, scheduler, supervisor and plan owners → actual completion through cleanup → daemon teardown. A shutdown-time graph-writer failure after the worker drain keeps its existing finite failure/retention contract.

Rejected: longer waits followed by teardown (same race); raising on a missed worker deadline (releases the PID lock); in-process force exit or a new timeout knob. The operator approved leaving any hard stop to the service manager. No service-manager configuration change, strategy-client lifetime repair (ARCH-04), or MCP remote-outcome change (ARCH-02) is in scope. No open scope decision remains; exact signal and lifecycle wiring belongs in design.
