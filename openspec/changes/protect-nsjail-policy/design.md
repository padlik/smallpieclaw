## Context

The reusable nsjail policy is cached in the writable session scratch directory. The per-call launch file also relies on the process temp directory, which startup may point at a mounted handoff directory. ADR-0015 establishes host-only placement for nsjail state; ADR-0026 and ADR-0028 preserve the frozen mount policy and private agent state home.

```text
[Host agent] -- writes/removes --> [Private host launch file]
     |                                       |
     +-- starts --> [nsjail] <-- reads ------+
                        |
                        +-- runs --> [Sandboxed command]
                                          |
                                          +-- uses --> [Existing scratch and approved mounts]
```

- The host agent owns generation and cleanup; nsjail reads the launch file before running the command.
- The launch file is not part of any mounted subtree. Jail scratch and handoff remain separate.
- The composition root supplies the resolved private state location; the builder does not infer it from temporary-directory environment variables.

## Goals / Non-Goals

**Goals:** Keep policy host-only while preserving the session-static mount table, per-invocation options, writable persistent `/tmp`, and `/tmp/<agent_name>` handoff.

**Non-Goals:** Change backend selection or fallback (SEC-02/03), mount permissions, or production namespace ownership.

## Decisions

- Cache reusable policy text in host process memory with thread-safe initialization. Caching a second disk file in private state would also isolate it, but adds a reload and cleanup path without a user-visible benefit.
- Place unique per-call files in a private runtime subdirectory of the resolved agent state home, consistent with ADR-0015. Do not rely on mode bits alone or on the default temp directory. Confirm the directory is outside all effective host bind-mount sources, including operator-approved ones, after path resolution. If placement cannot be assured, reject the invocation without executing the command.
- Preserve per-call timeout, environment, command and working directory. Delete the launch file after the invocation, including failure or timeout, and remove incomplete files on build failure. Any existing diagnostic copy is separate from launch state and must never become policy input.

## Risks / Trade-offs

- A broad mount or path alias could expose a nominally private directory → check the resolved sources used for the actual mount plan, including read-only sources.
- A VM test could verify policy formatting but miss production placement → use a real Linux jail for visibility and scratch checks, and cover the production configuration and cleanup wiring separately.

## Migration Plan

No persistent data or configuration migration. Restart the agent to activate the new placement. A rollback to a version with exposed policy restores SEC-01; disable affected shell use rather than relying on that rollback for isolation.

## Open Questions

No known decision or ADR supersession is required for this scope.
