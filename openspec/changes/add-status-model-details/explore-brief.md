# Explore brief — add-status-model-details

Scope was approved by the operator before scaffolding (grill-me round done in the calling session).

## Final approach
`/status` adds two plain-text lines directly below the selected-model line, only when a registry is wired
and `registry.view()` reports `selection_status == "active"` with an `active_model_id`:

```
Effort (new runs): medium
Capabilities: reasoning, tools, image input · Context: 128,000 tokens
```

### Effort line
| Condition | Rendered value |
|---|---|
| No saved override, or saved override not currently encodable | `default` (`DEFAULT_EFFORT_CHOICE`) |
| Saved override matching a current choice | that choice key (same text as `/effort`, `_effort_label`) |
Effective effort only; saved-vs-effective detail and the choice list stay in `/effort`.

### Capabilities line
| Metadata field (effective record) | Label when `True` |
|---|---|
| `reasoning` | `reasoning` |
| `tool_calling` | `tools` |
| `vision` | `image input` |
`False`/`None` fields are omitted (positive only; the list is not exhaustive). If none is `True`: `Capabilities: none` when all three are explicitly `False`, otherwise `Capabilities: unknown`.
Order fixed: reasoning, tools, image input.

### Context segment
| `context_tokens` | Rendered |
|---|---|
| positive int | exact comma-grouped count + ` tokens` (128000 → `128,000 tokens`; no rounding) |
| `None` | `unknown` |
Source: cached/effective metadata only (provider inventory + current public snapshot). No refresh.

## Unchanged cases
- No registry wired → legacy `llm_client` label, no new lines.
- Registry without active selection (`no_selection`, `saved_selection_unavailable`) → existing label, no new lines.
- Running pins, `/effort`, `/models`, refresh behaviour: untouched.

## Data flow
`cmd_status` (telegram_commands.py:178) → `_registry_selection_label` (:116) → `registry.view()`;
new read: `registry.effort_state(active_id)` (model_registry.py:599) for effective effort, and effective
`ModelRecord.metadata` via a read-only registry accessor (routing via `_route`, :678). Rendering helper
in telegram_formatter.py next to `_effort_label` (:921). No I/O, no persistence, no credential resolution.

## Rejected alternatives
- Showing saved + effective effort / choice list: duplicates `/effort`, noisier.
- Listing negative/unknown capabilities individually: noisy; positive-only chosen.
- Compact `k`/`M` context sizes (originally sampled as `128k`): rounding is ambiguous and misleading; exact grouped count chosen.
- Triggering a catalog refresh for missing metadata: `/status` must stay side-effect free.
- Showing the running run's pinned model/effort: pins are run-scoped; line explicitly says "new runs".

## Open questions (for design)
1. Resolved: exact comma-grouped count instead of compact rounding (rounding misleads for 131072 / 1048576).
2. Whether to expose a public registry accessor for effective metadata vs. reuse `effort_state` + view data.
3. Behaviour if `effort_state` raises (e.g. selector vanishes between calls): omit lines vs. `unknown`.
