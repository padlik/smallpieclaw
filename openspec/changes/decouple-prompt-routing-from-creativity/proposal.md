## Why

Live prompt assembly uses one mode for both template selection and section filtering. As a result, setting Main's creativity mode to `sub-agent` can select the plan-step prompt instead of the Main prompt.

## What Changes

- Select the live template family explicitly by run type: Main (including resume), on-demand, scheduled, and diagnostic runs use `system`; plan steps use `sub-agent`.
- Preserve existing section filtering, including the plan-step section mode, independently of template selection.
- Preserve compatibility for direct builder calls without explicit selection and retain both missing-directory fallbacks.
- Preserve context visibility for the normal routes: ordinary child prompts omit the parent payload, scheduled prompts retain their isolation, and plan-step prompts still render parent context when supplied.
- Leave `/show_ctx` (a research diagnostic), tool permissions, and prompt wording unchanged.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `structured-prompts`: Live template selection is independent of creativity mode and follows the runtime route.

## Impact

- Runtime prompt assembly, its loader interface, and regression coverage for routing, filtering, compatibility, and context visibility.
- No new configuration keys, dependencies, or user-facing commands.
