## Why

Repeated `file_read` calls for the same unchanged skill can add duplicate instructions to one model request, wasting input tokens. Reduce that duplication without letting the agent proceed on stale or missing instructions.

## What Changes

- Shorten repeated, identical full reads of a registered skill in the outgoing model request only when an earlier full result from the same run remains present.
- Start every new run and `/resume` with a fresh skill-read scope. Preserve prior checkpoint data, including tool calls and results, but do not use restored results to suppress a fresh read.
- Keep file reads, permissions, stored results, progress, and compaction threshold accounting unchanged. Do not retain skill activation across runs.

## Capabilities

### New Capabilities

- None.

### Modified Capabilities

- `skill-path-resolution`: Specify when a repeated registered skill read may be presented to the model as a short success rather than duplicating the full, path-resolved result.

## Impact

- ReAct request preparation and built-in file-read result provenance.
- Both native and JSON tool modes, including compaction and resume boundaries.
- No new dependencies, configuration, or checkpoint format changes.
