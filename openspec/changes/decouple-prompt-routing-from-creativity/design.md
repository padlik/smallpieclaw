## Context

`react_loop._assemble_system_prompt` passes one `mode` to `prompt_loader.build_system_prompt`. The loader uses it for both the directory and frontmatter filtering. AgentRuntime already forwards the optional construction-time `prompt_variant` to ReAct; plan steps are its only live producer. Main is wired separately. ADR-0007's construction boundary and the `agent-runtime-construction` defaults and option semantics stay intact.

## Goals / Non-Goals

**Goals:** Make directory selection explicit on every live route while preserving section filtering, compatibility, fallbacks and normal-route context visibility.

**Non-Goals:** Changing construction or config contracts, context collection, tool dispatch, prompt prose, or `/show_ctx`.

## Decisions

1. Add an optional keyword-only `template_family` to the loader builder, with explicit values `system` and `sub-agent`. When supplied, it selects the directory regardless of `mode`. When omitted, retain legacy inference (`mode == "sub-agent"` selects the child directory, otherwise system). Keep section filtering on `mode`. Rejecting the creativity value instead would change config compatibility without separating the two concerns.
2. Resolve the pair at live assembly. Reuse the existing depth-gated plan-step override; do not add a new runtime profile or construction option.

   | Live route | Family | Section mode |
   |---|---|---|
   | Main, including `/resume` | `system` | Configured creativity mode |
   | On-demand sub-agent | `system` | Configured creativity mode |
   | Scheduled agent | `system` | Configured creativity mode |
   | Diagnostic agent | `system` | Configured creativity mode |
   | Plan-step agent | `sub-agent` | `sub-agent` |

   The family is `sub-agent` only when the depth-gated override equals `sub-agent`; other override values still affect section mode only, as today. The new explicit argument accepts only the two supported families; an invalid explicit value raises `ValueError` rather than becoming a directory name.

   Do not route all children to the child directory: that would expose previously omitted parent payloads and remove recall or skill sections.

3. Keep the loader's check order: missing `prompts/system` takes the legacy Python path even if the child directory exists; otherwise a missing selected child directory uses system Markdown with the original section mode. Preserve the legacy builder's context handling rather than imposing normal Markdown visibility rules on it.

## Risks / Trade-offs

- Tests with default `mode: all` sections can miss filtering regressions → use mode-specific fixture sections and the colliding `sub-agent` creativity value.
- Tests that only capture runner kwargs can miss rendering leaks → assert rendered family markers and synthetic parent-context sentinels.

## Migration Plan

No config migration. Live callers use explicit selection; direct callers keep their legacy behavior without changes. Reverting the implementation restores the previous routing.

## Open Questions

None. No in-force ADR needs superseding.
