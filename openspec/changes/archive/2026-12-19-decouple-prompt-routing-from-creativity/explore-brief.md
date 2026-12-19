# Explore brief

Live prompt assembly must choose the template family independently from section filtering.

| Live run | Template family |
|---|---|
| Main (including `/resume`) | `system` |
| On-demand sub-agent | `system` |
| Scheduled agent | `system` |
| Diagnostic agent | `system` |
| Plan-step agent | `sub-agent` |

Runtime construction identifies the route; ReAct assembly supplies the family and the existing section-filtering mode separately to the loader. Retain the plan-step section mode. Direct builder callers that omit an explicit family retain legacy mode-based selection. Preserve missing-system Python fallback and missing-child fallback to system Markdown.

Keeping the overloaded selector leaves Main vulnerable to accidental child routing. Routing all children to child templates would change skill and recall visibility and could expose previously omitted parent payloads. Neither alternative is in scope. Ordinary child payload remains omitted on the normal route; scheduled context stays isolated; plan-step parent context remains rendered where it is today. No changes to `/show_ctx` (research diagnostic), prompt wording, or tool permissions.

No unresolved product decisions; implementation details belong in design.
