## ARCH-02: exploration brief

| What the local runtime knows | Outcome | Recovery |
| --- | --- | --- |
| Capacity, expiry, cancellation, or session closure prevented SDK handoff | Not dispatched (retain specific reason and existing authorization guidance) | No replay by the MCP wrapper; ordinary caller handling can continue |
| A definitive SDK tool result won | Report the result, including a reported tool failure | Existing handling |
| SDK handoff won but the result is unknown (deadline, cancellation, transport/session failure) | May have run | Stop automatic workflow continuation and recovery; verify external state before a new attempt |

Use bounded per-server admission before loop scheduling, one monotonic local deadline, and an atomic choice between withdrawal and SDK handoff. Keep the existing per-server worker; shortening the wait alone leaves stale work, a bounded loop queue alone leaves unbounded submissions, and a text warning alone leaves model and plan replay paths.

Runtime callers pass cancellation and workflow ownership through ReAct and the manager to tracked wrapper requests. A locally stamped uncertain outcome reaches the owning root, scheduled execution, or plan even if a child wait times out. Plan aggregation must not overwrite it with retry guidance or launch diagnostics. Existing unrelated work is not rolled back.

Scope: application-managed MCP tool requests and automatic continuation of the current workflow. No guarantee about remote cancellation, SDK retransmission, the OAuth probe, later schedule firings, or restarts. Open implementation details: internal capacity and the smallest shared ownership/notification interface; no new public knob.
