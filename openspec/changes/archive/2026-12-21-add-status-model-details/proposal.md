## Why

`/status` shows only the selected model's id, so an operator cannot see at a glance which reasoning effort new runs will use or what the model can do (reasoning, tools, image input) and how large its context is. That information already exists in the model registry's cached metadata and effort state; surfacing it read-only in `/status` removes a trip through `/effort` and `/models`.

## What Changes

- When a model registry is wired and has an active selection, `/status` adds two lines directly below the selected-model line:
  - `Effort (new runs): <choice>` — the **effective** effort new runs would be pinned with: the saved override when it is currently encodable for the model, otherwise `default`. Saved-vs-effective detail and the list of choices remain in `/effort`.
  - `Capabilities: <list> · Context: <size>` (e.g. `Capabilities: reasoning, tools, image input · Context: 128,000 tokens`) — positive capabilities only, in the fixed order `reasoning`, `tools`, `image input` (from `reasoning`, `tool_calling`, `vision` being true); the list is not exhaustive. When none is true: `none` if all three are explicitly false, otherwise `unknown`. Context is the cached `context_tokens` as an exact comma-grouped count plus ` tokens` (e.g. `128,000 tokens`), or `unknown` when missing.
- All values come from cached/effective registry data only: no catalog refresh, no persistence, no credential resolution, no network I/O.
- Running runs' pinned model and effort are not shown or changed; the label says "new runs".
- No behaviour change when no registry is wired (legacy `llm_client` label) or when the registry has no active selection (`no_selection`, `saved_selection_unavailable`): no new lines appear.
- `/effort`, `/models`, refresh behaviour and run admission are unchanged.

## Capabilities

### New Capabilities

_None._

### Modified Capabilities

- `telegram-command-surface`: `/status` gains the effective-effort and capabilities/context lines for an active registry selection, with the unchanged-behaviour cases above.

## Impact

- Code: `telegram_commands.py` (`cmd_status`, near `_registry_selection_label`), `telegram_formatter.py` (rendering helper next to `_effort_label`), possibly a read-only accessor in `model_registry.py` for the active model's effective metadata (reusing `effort_state` / `_route`; decided in design).
- Tests: `/status` unit tests for active selection (override, default, capabilities present/absent, context present/missing) and the unchanged no-registry / no-selection paths.
- Docs: `/status` description in README/help if it enumerates the output.
- No new dependencies, config keys, or persisted data. Not breaking.
