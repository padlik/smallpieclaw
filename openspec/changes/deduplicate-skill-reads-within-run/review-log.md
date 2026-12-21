## proposal Round 1

Clean pass. Carry nonblocking clarifications into design and specs: exact match key, unregistered fallback exclusion, unchanged checkpoint/log/monitor behavior, and native result pairing.

## design Round 1

Clean pass. Verify provenance survives retained messages and JSON conversion, but does not survive replacement by a summary. Cover a matching restored result on resume.

## specs Round 1

Clean pass. All eligibility rows are covered; no conflict with existing path-substitution requirements.

## tasks Round 1

Clean pass for tasks and ADR manifest. Optional test assertions: retries preserve the send-only projection, summaries see no shortened results, and checkpoints saved after a projected send retain the full result.
