## Context

The ReAct loop appends full tool results to canonical history, may compact it before a send, and linearizes native tool turns for JSON mode. Replacing a stored result when dispatch returns is unsafe: the next compaction can remove the original while retaining the shortened repeat.

## Goals / Non-Goals

**Goals:** Reduce outgoing input tokens for same-run repeated skill reads, without losing the only full copy or changing tool execution.

**Non-Goals:** Disk caching, skipped authorization or reads, prompt-policy changes, cross-run retention, or changes to checkpoint contents, progress, logs, context-monitor snapshots, or threshold accounting.

## Decisions

1. **Capture provenance at the source.** The built-in reader provides internal evidence of a successful complete read of a registered skill: actual resolved path and effective read range. The loop associates that evidence and exact formatted result with the appended result message in run-local state. Unregistered reads, including the registry-unavailable path-substitution fallback, are ineligible. Never infer provenance from message text or model-provided tool arguments alone.
2. **Project at the send boundary.** After compaction and mode conversion, produce an outgoing copy for the existing native or JSON chat call. Carry an explicit source association for each retained eligible result; the existing one-to-one JSON linearization can use positional correspondence for that conversion, not across compaction. Scan in message order: emit the first eligible result in full; shorten later results only when their resolved path, effective range, and exact formatted result match an earlier eligible full result in that payload. If provenance is lost or uncertain, emit the full result. The success notice replaces content only, preserving the message role and native call/result ID. Never publish the projected list into canonical history.
3. **Reset at run admission, including resume.** Provenance is not serialized or reconstructed from checkpoint history. The first successful skill read in the resumed run is full regardless of restored tool turns. Existing compaction and context monitoring continue to operate on canonical history. Apply the projection only to ordinary ReAct sends, including retries and native-to-JSON fallback, not compaction summary requests.

These choices preserve the applicable boundaries in ADR-0026 (file policy), ADR-0047 (canonical chat methods and native compatibility), ADR-0043 (input counts and compaction), and ADR-0049 (durable recovery). They do not supersede those decisions.

## Risks / Trade-offs

- Original removed by compaction → match only against earlier full eligible results in the outgoing payload.
- Misidentification after conversion or resume → require verified provenance and fail open to full content.
- Canonical history is still larger than the outbound prompt → compaction may trigger at the same time as before, and context-monitor estimates intentionally remain unchanged.

## Migration Plan

No persisted data, schema, or configuration migration. Rollback restores full outgoing tool results without changing stored history.

## Open Questions

None.
