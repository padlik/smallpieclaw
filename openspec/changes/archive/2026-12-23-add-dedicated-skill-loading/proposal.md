## Why

Today skills are activated through `file_read` on a `SKILL.md` path. Ordinary file reading and skill activation are therefore the same operation, and the harness cannot tell which skills are active. Repeat loads and post-compaction state are unreliable as a result. A dedicated, ID-based activation path separates the two and makes activation state explicit and short-lived.

## What Changes

- Add a built-in tool `skill_load(id)` that activates a registered skill by its exact `SkillRegistry` name and returns the skill body. No text, path or fuzzy matching. An unknown ID returns an actionable error.
- `skill_load` enforces the existing path-policy and confirmation authorization for the skill directory. Access is not widened.
- `skill_load` rewrites skill-relative paths in its output against the registry's skill directory.
- `file_read` is unchanged for all existing cases: same authorization, output and SKILL.md path rewriting. It never counts as activation, never sets or consumes an activation marker and never affects short-response reuse.
- The harness attaches a private activation marker only to a complete activation result that was inserted successfully. Denied, failed, partial or truncated loads set no marker. The marker survives only intact history conversion. Splitting, summarizing or truncating drops it.
- A repeat `skill_load` for the same ID returns a short "already active" response only if the whole marked same-ID activation is still present in the history being sent. Otherwise it returns the full fresh body. A pending result is resolved after compaction or conversion and before the ordinary model send.
- Activation markers are never persisted, and checkpoint restore never restores them. Restored history (fresh run, `/resume`) keeps its messages but has no active skills.
- Prompt guidance: the AVAILABLE SKILLS section lists skill IDs and tells the model to activate skills with `skill_load(id)`, replacing the current "read SKILL.md via file_read to activate a skill" line. Only the guidance text changes; `file_read` behaviour does not.

## Capabilities

### New Capabilities
- `skill-activation`: the `skill_load(id)` tool contract, exact-ID resolution, authorization, the activation marker lifecycle, repeat-load and post-compaction resolution, and non-persistence across fresh runs and `/resume`.

### Modified Capabilities
- `builtin-tool-execution`: registers `skill_load` as a declared built-in with deterministic dispatch.
- `skill-path-resolution`: adds path substitution for `skill_load` output, rooted at the registry skill directory. The existing `file_read` substitution requirements are unchanged.

## Impact

- Code: `builtin_tools/` (new tool module and `descriptors.py` registry entry), `builtin_executor.py` dispatch, `skill_registry.py` (lookup only), `prompt_builder.format_skills`, `react_loop.py` / `context_manager.py` / `native_turns.py` (marker survival and pre-send resolution), `vulture_whitelist.py` if needed.
- Persistence: no schema change. Markers stay out of `conversation-persistence` and checkpoint data.
- Docs: AGENTS.md key-modules table and README skill usage.
- Not affected: the `deduplicate-skill-reads-within-run` change (left as is).
- Open questions are recorded in `explore-brief.md`. Design resolves them.
