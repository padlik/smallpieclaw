## Why

The daemon can remove scratch storage and close shared services while scheduled dispatchers or agent workers are still executing or cleaning up. ARCH-03 fixes that lifetime race and makes it clear that missing the drain deadline is not a successful shutdown.

## What Changes

- On a graceful stop request, close admission to new work and request cooperative cancellation of admitted work where supported. Start quiescing before Telegram waits for pending handlers.
- Require the Telegram turn, scheduler, supervisor, and plan execution paths to account for covered work through completion and cleanup before releasing their shared dependencies or the daemon's PID lock. Preserve the supervisor's queue-first cancellation and exactly-once cleanup.
- If the internal drain deadline passes with covered work still live, report that shutdown is overdue and continue draining without reopening admission. Finish gracefully if workers unwind; the service manager alone enforces any hard stop. Do not add a timeout setting or change service-manager configuration.
- Keep the graph writer's existing finite stop-failure behavior, MCP request/outcome semantics, and strategy extraction's borrowed-client lifetime out of this change.

## Capabilities

### New Capabilities

- `daemon-shutdown`: Orders admission closure, cooperative cancellation, worker drain and teardown; defines overdue shutdown and ownership of the hard stop.

### Modified Capabilities

None. The daemon-level policy composes existing scheduler, subagent, persistence, graph and logging contracts without replacing them.

## Impact

- Daemon composition and signal handling, Telegram ingress and root turns, scheduler dispatch, subagent supervision, and plan execution.
- Operator logs and shutdown timing; no new public command, configuration key, dependency, or service-manager setup step.
- Deterministic regressions with no VM, network service, or external provider required.
