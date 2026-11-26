## 1. Standalone helper

- [ ] 1.1 Test-first in `tests/test_migrate_model_config.py`: implement no-argument invocation, cwd input, supported legacy/current shapes and safe failures (status 0/1/2, no partial stdout). Keep code in `migrate_model_config.py`; follow ADR-0050's boundary.
- [ ] 1.2 Test-first: implement provider-default inheritance, empty-versus-absent values, effective endpoint reconstruction, deterministic grouping/IDs and unused-account preservation. Cover distinct secrets, hardcoded Google/Anthropic endpoints, missing OpenAI/OpenRouter endpoints and unsupported local Ollama warnings.
- [ ] 1.3 Test-first: implement explicit embeddings reconstruction from legacy raw runtime behavior, including present/absent section, exact main default, key/endpoint precedence, Google endpoint, non-native compatible adapter and genuinely unresolved model/default cases.
- [ ] 1.4 Test-first: implement explicit graph extraction reconstruction with exact-ID/name/alias/default/first-model resolution, warnings when a supplied selector is not honored, adapter rather than connection ID, credential/endpoint recovery and disabled/absent graph preservation.
- [ ] 1.5 Test-first: implement obsolete model/agent/retry cleanup and static warning comments. Cover explicit agent retry precedence, active-model/provider/default 5/2, differing retry policies, context-limit semantics, diagnostics and retired retry timeout; preserve unrelated fields.

## 2. Output and user guidance

- [ ] 2.1 Test-first: finish local TOML serialization, reparse-before-print and deterministic warning placement. Verify nested MCP arrays/tables, quoted keys, Unicode, escapes, dates/times and opaque credential/reference round-trips without new dependencies.
- [ ] 2.2 Add focused subprocess and guarded-unit coverage proving no writes, other config/state reads, network, credential resolution, prompts or daemon imports; safe errors/comments never leak sensitive sentinels. Add an explicit regression invoking the helper then confirming the unchanged legacy file still fails daemon validation and input/selection/cache/scheduler files remain unchanged. Confirm current-shape pass-through and run relevant existing rejection tests.
- [ ] 2.3 Update README manual-upgrade guidance with `python migrate_model_config.py`, optional `> config.new.toml`, stdout sensitivity, warning/review expectations, current-input pass-through, no scheduler support, and existing `/models` selection. Explicitly warn never to redirect onto input `config.toml`; keep runtime error messages unchanged.

## 3. Final verification

- [ ] 3.1 Run focused helper tests and relevant existing config/auxiliary-service/rejection tests. Run required `ruff check .` and `vulture . vulture_whitelist.py --min-confidence 80` after code changes; before completion run `make check`, `git diff --check` and `openspec validate add-model-config-helper --type change --strict`. Record commands, statuses and skips; do not modify rules or baseline tests to hide failures.
