# Activate skills through a dedicated, run-scoped tool

## Status

Accepted on 2026-12-22.

## Date

2026-12-22

## Supersedes

None. This decision does not change ADR-0043 (compaction), ADR-0026 (path policy), ADR-0027 (confirmation signaling and grant ledger), ADR-0049 (durable recovery), or ADR-0057 (lifecycle event identity).

## Context

A skill was activated as a side effect of the model calling `file_read` on a registered `SKILL.md`. Ordinary reads and activation were the same operation, so the harness could not tell which skills were active. That made repeat loads and post-compaction state guesswork. Attempts to deduplicate inside `file_read` would have given an ordinary read hidden activation semantics.

## Considered Options

- Keep activation in `file_read` and add dedup or markers there. This couples a general file tool to skill state, and every allowed read of a SKILL.md would become ambiguous.
- Inject skill bodies by the harness outside the tool protocol. This loses the model's explicit request, the per-call authorization and the confirmation flow.
- Add a dedicated `skill_load(id)` built-in. Its activation state is owned by the harness, held only in memory for the run, and tied to one inserted result.

## Decision

Skill activation is a separate built-in, `skill_load(id)`.

- **Resolution:** the ID is resolved only by exact `SkillRegistry` name.
- **Authorization:** a full load uses the same path policy, grant ledger and confirmation lifecycle as reading the file. Grants are keyed by `skill_load`, and a load never widens authorization.
- **Deferred result:** dispatch does no I/O. The result is resolved before the next model send:
  - A short "already active" result is used when the same-ID activation result from this run survives intact in the request actually sent (native or linearized) and a re-check that never prompts passes. A short result reads nothing.
  - Otherwise the current result carries the full body.
- **Activation state:** associated with one specific result message, never sent on the wire, never written to checkpoints or persisted history, and never restored. A fresh run and `/resume` start with no active skills.
- **Compaction and logging:** placeholders stay within ADR-0043's existing retained tail and are finalized on every exit. Lifecycle events use the existing deferred-call shapes.
- **`file_read` is unchanged** and never activates a skill.

## Consequences

- Good: activation is explicit, testable and separate from file access.
- Good: skill bodies are not duplicated in the context while an activation survives.
- Good: no new persistence format, and recovery data cannot carry stale activation state.
- Bad: a confirmation for a load appears at the start of the next step rather than at dispatch, and a lifecycle span stays open across a step boundary.
- Bad: after `/resume` or in a new run, the first load re-sends the full body even though restored history contains it.
- Bad: a full body inserted after compaction can push one send past the compaction threshold. ADR-0043 forbids repairing that within the step.
- Neutral: a new `deferred` execution disposition and the `skill_load` grant key extend existing contracts without changing their semantics.
