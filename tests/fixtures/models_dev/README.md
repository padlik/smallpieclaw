# models.dev decoder fixtures

Decoder test inputs only. They are not runtime capability tables and are never
loaded by production code.

- `public_snapshot_2026-12-01.json` — a projection of four public records from
  `https://models.dev/api.json`, retrieved 2026-12-01 (`ollama-cloud` and
  `cortecs` `deepseek-v4.1-flash`, `openai` `gpt-4o`, `evroc` `evroc/roc`).
  Only `id`, provider `api` and the decoded model fields (`limit`,
  `modalities`, `tool_call`, `reasoning`, `reasoning_options`, `temperature`)
  were kept; pricing, environment variable names, package names, descriptions
  and every other field were discarded. Values are otherwise verbatim.
- `synthetic_edge_cases.json` — hand-written, not from the live service. It
  exercises the upstream schema contract (null/`"null"`/`"default"` sentinels,
  malformed sibling options, known-empty controls, explicit `reasoning=false`)
  that the 2026-12-01 snapshot does not happen to contain.
