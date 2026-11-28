## proposal Round 1 — 2026-11-29
### 🔴 Fixed
- none
### 🟡 Addressed
- Native-tool adapter set made explicit in What Changes.
- Runtime embeddings after-set (`openai`, `google`) stated.
- Cache rejection wording aligned with brief (whole cache rejected as corrupt, existing notice).
- Deferred to specs batch: check provider-model-catalog for generic paging/metadata wording needing a delta.
### 🔴 Outstanding
- none

Result: proposal frozen.

## design Round 1 — 2026-11-29
### 🔴 Fixed
- none
### 🟡 Addressed
- Migration step spells exact per-section edits (graph uses `extraction_base_url`).
- Risk added: missing base_url routes to api.openai.com -> docs always show explicit base_url.
- D4 lists removal of openrouter default origin/path and endpoint-prefix rules.
- ADR-0044 citation reworded to "follows the precedent".
- Diagram label spelled out.
### 🔴 Outstanding
- none

Result: design frozen (declarative fixes only).

## specs Round 1 — 2026-11-29
### 🔴 Fixed
- none
### 🟡 Addressed
- OpenAI-compatible scenario restricted to chat and discovery (embeddings never inherit from chat connections).
- Not adopted: naming the `type` key in the rejection scenario (generic error is the user-confirmed behaviour; precision left to tests).
### 🔴 Outstanding
- none

Result: specs frozen.

## adr Round 1 — 2026-11-29
### 🔴 Fixed
- none
### 🟡 Addressed
- Manifest ADR-0009 line reworded (0009 does not enumerate adapters).
- ADR-0051 Decision trimmed to the principle + ADR-0044 precedent.
### 🔴 Outstanding
- none

Result: adr frozen.

## tasks Round 1 — 2026-11-29
### 🔴 Fixed
- none
### 🟡 Addressed
- 3.3 also rewords `embedding_client.py:45` docstring (else 6.3 audit fails).
- 1.3 handles chat-routing param in `tests/test_graph_model_budget.py:104-106`.
- 3.2 states removal/rewrite of openrouter cases in `tests/test_request_fields_6_3.py`.
- 2.1 reframed as coverage-preserving refactor; openrouter-only safety cases in `tests/test_model_discovery.py` enumerated.
- 1.2 limited to `tests/test_config_schema.py`; embedding parametrize left to 3.3.
- 1.5 and 3.1 name exact fixtures/base_url needs.
### 🔴 Outstanding
- none

Result: tasks frozen. Planning complete.

## tasks rewrite — 2026-11-29 (user direction)
User: "Correct test first, then the rest ... keep it simple ... Do not write new tests." tasks.md rewritten to 6 tasks (RED: correct existing tests; GREEN: remove code; docs; verify).

## tasks Round 2 — 2026-11-29
### 🔴 Fixed
- Cache-with-openrouter-row scenario had no existing test. User chose to drop the scenario (specs + tasks unfrozen); no test row added.
### 🟡 Addressed
- 1.3: origin test in `tests/test_request_fields_6_3.py` converted, not dropped; red expectation clarified (config-schema message tests).
### 🔴 Outstanding
- none (pending re-review of specs/tasks after scenario removal)

## specs+tasks Round 3 — 2026-11-29
### 🔴 Fixed
- none
### 🟡 Addressed
- none
### 🔴 Outstanding
- none

Result: specs and tasks frozen. Planning complete.
