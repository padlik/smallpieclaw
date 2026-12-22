# Explore brief: add-dedicated-skill-loading

Status: scope settled in the discussion (grill-me). This brief records the decisions; it is not a spec.

## Problem

Today a skill is "activated" when the model calls `file_read` on a `SKILL.md` path listed in the prompt (`prompt_builder.format_skills`: "read SKILL.md via file_read to activate a skill"). Path substitution (`skill-path-resolution`) depends on `file_read` noticing a registered SKILL.md. That mixes ordinary file reading with skill activation. Nothing reliably tracks which skills are active, so repeated reads and post-compaction state are guesswork. The superseded change `deduplicate-skill-reads-within-run` tried to fix this inside `file_read`. It stays untouched and is not part of this change.

## Decisions

1. **Dedicated tool.** New built-in `skill_load(id)`. `id` is the existing `SkillRegistry` name (frontmatter `name`, the registry key). Lookup is exact only: no case-folding, fuzzy matching, path or text matching. An unknown ID returns an actionable error and activates nothing.
2. **Authorization unchanged.** `skill_load` goes through the same path-policy and confirmation gates that already apply to reading the skill directory. It does not bypass or widen access.
3. **`file_read` unchanged.** For every existing case, `file_read` keeps its current authorization, output and `skill-path-resolution` path rewriting, including for `SKILL.md`. It never counts as activation, never sets or consumes an activation marker and never affects short-response reuse.
4. **Activation marker.** A private, harness-internal marker is attached only when a complete activation result (the full skill body) has been inserted into history successfully. Denied, failed, partial or truncated loads get no marker. `skill_load` rewrites paths relative to the registry's skill directory (`Skill.path`). The marker survives only intact history conversion (for example a native↔linearized turn reshape that keeps the whole result). Any transformation that splits, summarizes or truncates the result drops the marker.
5. **Repeat loads.** If an intact marked activation for the same ID is still in the history that will be sent, `skill_load` may return a short "already active" response. Otherwise it returns the full fresh body in the current result.
6. **Compaction/conversion ordering.** Any pending `skill_load` result is resolved (short vs. full) against the history as it will actually be sent, after compaction or conversion and before the ordinary model send. The short response is reused only when the whole same-ID activation survived. Otherwise the current result carries the full fresh body.
7. **No persistence of activation.** Markers are never persisted, and checkpoint restore never restores them. Persisted chat history is still restored as today, but a fresh run and `/resume` both start with no active skills. A later `skill_load` returns the full body. The user confirmed this is the expected behaviour.
8. **Prompt guidance.** The AVAILABLE SKILLS section lists skill IDs and tells the model to activate a skill with `skill_load(id)`. It no longer says to read SKILL.md via `file_read`. Only this guidance text changes; `file_read` itself does not.

## Out of scope

- Editing or archiving `deduplicate-skill-reads-within-run`.
- Changing skill discovery and frontmatter parsing.
- Any change to `file_read` behaviour.

## Open implementation questions (for design)

- Exact attachment point of the marker (message metadata vs. a side table keyed by call ID) and which existing in-memory conversion paths count as "intact" (for example `native_turns` linearization).
- Whether `skill_load` is available to sub-agents (depth 1) and plan steps, and whether markers are per-agent history (assumed yes).
- Wording of the short "already active" response, the unknown-ID error and the exact `format_skills` text.
