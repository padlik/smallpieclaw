## Context

The reusable nsjail policy was cached in writable session scratch, and the per-call launch file relied on the process temp directory. The proposal requires both to stay outside the sandboxed command's reach. ADR-0015 establishes that sandbox policy must remain outside the jail's write scope; ADR-0026 and ADR-0028 preserve the existing mount policy and private agent state.

```text
[Host agent] -- renders --> [Anonymous per-call config]
     |                               |
     +-- launches nsjail ------------+-- nsjail reads before setup
                 |
                 +-- runs command with existing stdin, scratch and mounts
```

## Goals / Non-Goals

**Goals:** Keep policy host-only while preserving the session-static mount table, per-invocation options, writable persistent `/tmp`, and `/tmp/<agent_name>` handoff.

**Non-Goals:** Change backend selection or availability fallback (SEC-02/03), mount permissions, or production namespace ownership. No new dependency or minimum nsjail version increase.

## Decisions

- **Keep the policy and launch config in memory.** The builder initializes the reusable text once under a lock, then renders independent per-call text with the existing command, timeout, working directory and environment handling. The shell launch path owns a fresh Linux anonymous memory file for each call and passes only its descriptor to nsjail via the existing path-based `--config` option. Use the same handoff for direct and `systemd-run --user --scope` launches. Command stdin remains independent. Neither the descriptor nor a named launch artifact is available to the jailed command.
- **Fail closed on config handoff errors.** Create and completely populate the anonymous input before launching nsjail. A preparation or config-loading failure must not run the requested command in the jail or retry it on the host. The host closes its descriptor on all exit paths, including partial preparation, launch failure and timeout; there is no named-file fallback. Backend availability behavior unrelated to config handoff is unchanged.
- **Keep diagnostics separate.** Preserve opt-in setup-failure diagnostics as best-effort output to existing private state, using the rendered text, never reopening the launch input. Skip the dump if its destination cannot be kept host-only. A dump is never reused as policy.
- **Alternatives rejected.** CLI flags cannot express the existing synthetic DNS content or optional mount settings. Using stdin for config consumes the command's input. Named files require proving storage cannot be reached through jail mounts; last-ordered masks worked for each explicitly tested destination but do not protect the host-side read or cover an unmasked destination. Anonymous input avoids that problem without changing mounts.

## Risks / Trade-offs

- A launcher could drop the descriptor before nsjail reads it, or pass it into the jailed command → test the production handoff directly and through the scope wrapper; check descriptor absence without reading its contents. Disposable Linux experiments passed on official nsjail 2.9 and the VM's recent 3.x build.
- Anonymous input requires Linux support and a usable host descriptor path → keep Python 3.9 compatibility and return an actionable error if anonymous input is unavailable; do not generate a named launch file.

## Migration Plan

No persistent data or configuration migration. Restart the agent to use the anonymous handoff. A rollback to a version with exposed policy restores SEC-01; disable affected shell use rather than relying on that rollback for isolation.

## Open Questions

No known decision or ADR supersession is required for this scope.
