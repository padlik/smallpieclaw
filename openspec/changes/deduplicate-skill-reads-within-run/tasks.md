## 1. Capture read provenance

- [ ] 1.1 Test and capture internal provenance for successful complete reads of registered skills: resolved path and effective range. Verify partial, failed, denied and unregistered reads are ineligible without changing file-read behavior or reporting.
- [ ] 1.2 Associate this provenance and exact formatted content with the canonical result in run-local state. Test that a new run and `/resume` start with no eligible earlier reads, and that restored tool calls and results remain intact.

## 2. Shorten only outgoing duplicates

- [ ] 2.1 Project outgoing result content after compaction and mode conversion without mutating canonical messages. Verify that native and JSON requests send the first eligible result in full and shorten an exact repeat while preserving native call/result IDs.
- [ ] 2.2 Verify outgoing requests for native-to-JSON fallback, a changed body, a different path or range, and unverified provenance. Confirm both duplicate reads still execute normally.
- [ ] 2.3 Force compaction after the repeat executes and before its next send. Verify that the repeat is full if the original was removed, but remains eligible for shortening if the original survives. Confirm compaction summaries, thresholds and context-monitor snapshots are unchanged.

## 3. Verify and document

- [ ] 3.1 Update the README skills section to document same-run reuse and fresh reads after `/resume`.
- [ ] 3.2 Run `pytest tests/test_skill_path_resolution.py tests/test_react_loop.py tests/test_native_tool_contract.py tests/test_context_manager.py tests/test_compaction_publish_6_5.py tests/test_react_loop_error_recovery.py`, `ruff check .`, and `vulture . vulture_whitelist.py --min-confidence 80`. Do not run VM-backed tests without explicit approval.
- [ ] 3.3 Before archive, run `openspec validate deduplicate-skill-reads-within-run --type change --strict`.
