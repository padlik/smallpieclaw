## Agreed behavior

| Case | Outcome |
|---|---|
| Backend omitted or exactly `"nsjail"` | Initialize nsjail support; no startup test jail. |
| Any other explicit backend | Configuration error; remove the setting or use `"nsjail"`. |
| Startup prerequisites missing | Other tools stay available; omit `shell` from model offers and refuse direct calls. Fix the prerequisite and restart. |
| Initialized backend; launcher disappears, config preparation fails, or a fresh jail fails to start | Fail this invocation; no automatic replay and no persistent disable. A later call may try again. Claim the command did not run only when established. |
| Jailed command finishes, exits nonzero, or times out | Preserve normal command results; do not disable shell. |

**Boundary:** config parser → startup readiness → tool offers; interactive calls, approved calls, scheduled jobs and plan steps → shared execution check → protected SEC-01 config handoff → fresh nsjail invocation. Approval remains a separate gate; no caller or failure can select a host shell.

**Rejected:** default or opt-in unconfined backends, including PTY; approval as a route to host execution; and requiring restart after a single runtime failure. A subprocess launching nsjail is not a host-shell backend.

**Out of scope:** SEC-01's existing policy protection, alternative sandbox providers, and changes to existing in-jail policies. No open policy decisions.
