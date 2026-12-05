## Why

The built-in `shell` tool can execute commands without isolation by default or fall back to the host when nsjail is unavailable (SEC-02 and SEC-03). Operator confirmation is separate from isolation and cannot substitute for it.

## What Changes

- **BREAKING:** Omit `[agent].shell_backend` or set it to `"nsjail"`; reject every other explicit value at startup with migration guidance. Remove the unconfined subprocess and PTY backends.
- If startup prerequisites are missing, leave the rest of the agent operational, omit `shell` from model tool offers, and refuse calls that still reference it. Restore the prerequisites and restart to enable it. Startup does not launch a test jail.
- After successful initialization, failure to locate nsjail, prepare its config, or establish a fresh jail fails only the current invocation. No host fallback or automatic replay; a later call may try again. Report that the command did not run only when that is established. Preserve ordinary jailed command results, including nonzero exits and timeouts.
- Enforce isolation at execution for interactive calls, post-approval calls, scheduled jobs and plan steps. Keep existing approval rules for eligible isolated calls; approval cannot override unavailability.
- Preserve SEC-01's protected config handoff and existing in-jail policies. A subprocess may launch nsjail itself; it may not interpret the user command on the host. Adding another isolation provider is out of scope.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `nsjail-shell-sandboxing`: require isolated-only configuration and execution, with distinct startup and per-call availability behavior.
- `builtin-tool-execution`: replace the no-nsjail confirmation fallback with refusal and keep execution checks authoritative after approval.

## Impact

- Agent config validation, startup readiness, tool advertisement and dispatch, including confirmation, scheduled, and plan paths.
- Shell backend implementation, configuration examples, and operator documentation. Existing deployments using a legacy host backend must remove that setting or select `"nsjail"`; hosts without usable nsjail retain other tools but cannot run shell commands.
- Regression coverage for configuration, unavailable startup, runtime refusal and recovery, and normal jailed command outcomes.
