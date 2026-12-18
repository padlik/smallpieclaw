## 1. Separate loader inputs

- [x] 1.1 Add focused render tests in `tests/test_prompt_loader.py` for explicit family overriding mode-based inference, mode-specific filtering, omitted-family compatibility, invalid explicit values, and both missing-directory fallbacks (including the legacy parent-context behavior).
- [x] 1.2 Implement explicit `template_family` in `prompt_loader.py`, preserving legacy inference for direct callers and existing fallback ordering. Run `pytest -q tests/test_prompt_loader.py`.

## 2. Wire live prompt assembly

- [x] 2.1 Update `react_loop.py` to pass the family and section mode independently. Render prompts through the live assembly path for Main (including `/resume`), on-demand, scheduled, diagnostic, and plan-step runs. Cover `creativity_mode="sub-agent"` on the system routes, plan-step filtering, and a non-child override such as `planner`.
- [x] 2.2 Verify synthetic sentinels through real Markdown rendering: ordinary child parent payload is absent, scheduled runs omit parent and operator recall, and plan steps render the supplied parent summary. Extend `tests/test_context_payload.py` and adjacent route tests as needed. Leave `/show_ctx`, construction defaults, tool permissions, and prompt prose untouched.

## 3. Document and validate

- [x] 3.1 Document the live route mapping and compatibility behavior in `AGENTS.md` under the prompt loader's Key Modules entry or Conventions.
- [x] 3.2 Run `ruff check .`, the project Vulture check, and explicit no-VM test files covering prompt loading, context payloads, plan steps, diagnostics, scheduled dispatch, and resume. Obtain separate approval before invoking the full VM-backed suite.
- [x] 3.3 Run `openspec validate decouple-prompt-routing-from-creativity --type change --strict` before archive.
