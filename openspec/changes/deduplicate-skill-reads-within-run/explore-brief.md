## Decision

Deduplicate repeated skill bodies only in the outgoing model request. A new run or `/resume` starts with no eligible earlier reads. Resume preserves checkpoint history, including previous tool calls and results.

| Read and context | Outgoing result |
|---|---|
| First successful complete registered skill read in this run | Full current body |
| Same resolved skill path, effective range, and exact formatted result from this run; earlier full result survives in the final payload | Short success, preserving tool pairing |
| Prior result missing, compacted away, or from checkpoint history only | Full result |
| Changed body, different path or range, partial read, failure, denial, or uncertain provenance | Normal unmodified result |

`file_read` executes with existing permissions and records its full result in loop history. The loop tracks eligible read provenance in memory for the current run. Request preparation carries that provenance through compaction and tool-format conversion, then shortens eligible results only in the outgoing copy. Checkpoints, logs, progress, and compaction threshold accounting retain their current behavior.

Rejected: prompt-only guidance cannot guarantee deduplication; shortening stored results can leave only a placeholder after compaction; a disk cache does not save model tokens; cross-run carry-forward is out of scope.

Open questions: none affecting the behavior contract.
