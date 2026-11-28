## 1. Retained behavior and affected cleanup

- [x] 1.1 Test-first in `tests/test_migrate_model_config.py`: implement no-argument invocation, cwd input, supported legacy/current shapes and safe failures (status 0/1/2, no partial stdout). Keep code in `migrate_model_config.py`; follow ADR-0050's boundary.
- [x] 1.2 Test-first: implement provider-default inheritance, empty-versus-absent values, effective endpoint reconstruction, deterministic grouping/IDs and unused-account preservation. Cover distinct secrets, hardcoded Google/Anthropic endpoints, missing OpenAI/OpenRouter endpoints and unsupported local Ollama warnings.
- [x] 1.3 Test-first: implement explicit embeddings reconstruction from legacy raw runtime behavior, including present/absent section, exact main default, key/endpoint precedence, Google endpoint, non-native compatible adapter and genuinely unresolved model/default cases.
- [x] 1.4 Test-first: implement explicit graph extraction reconstruction with exact-ID/name/alias/default/first-model resolution, warnings when a supplied selector is not honored, adapter rather than connection ID, credential/endpoint recovery and disabled/absent graph preservation.
- [x] 1.5 Test-first: adapt obsolete model/agent/retry cleanup to disable original statements in place instead of deleting them. Preserve explicit agent retry precedence, active-model/provider/default 5/2, differing-policy warnings, context-limit semantics, diagnostic retirement and retry-timeout retirement; distinguish retained original values from newly generated value-free explanations.

## 2. Source-preserving edits

- [x] 2.1 Test-first: map ordinary assignments and table headers to source spans without rebuilding source text. Cover basic/literal strings, multiline strings, arrays, inline comments, blank lines and header-like text inside values; fail safely for unresolvable spans without whole-file serialization.
- [x] 2.2 Test-first: map quoted/dotted keys, inline-table assignments, nested tables and arrays of tables to logical ownership. Verify interleaved sections and MCP env/oauth tables remain attributable without regex-only header detection or new dependencies.
- [x] 2.3 Test-first: render non-overlapping edits with complete deprecated statements inside static BEGIN/END blocks. Preserve original line content/order, existing standalone comments, indentation and blank lines; test multiline continuation/comment-like lines, marker collisions, LF/CRLF, mixed line endings and final-newline state including append separators.
- [x] 2.4 Test-first: comment original provider sections and place each adapter's complete connection group immediately afterward, not beside model blocks. Preserve connection-ID assignment, tuple deduplication and unused provider-default accounts; test absent-provider insertion before the first deprecated model in first-model order.
- [x] 2.5 Test-first: place changed auxiliary fields beside commented originals, preserve unchanged fields verbatim and insert missing fields in their logical section. Cover ordinary headers, dotted keys, complete inline-assignment replacement, nested-table boundaries and absent-section append order without duplicate tables or accidental graph enabling.

## 3. Output guarantees and guidance

- [x] 3.1 Test-first: return current-shape input exactly unchanged, including comments, line endings, final-newline state and leftover obsolete keys. Reparse edited legacy output and compare active semantic values with the intended transformation before stdout; cover mapping/render faults and no partial output, without production parse_config imports.
- [x] 3.2 Update subprocess/guarded-unit regressions proving no writes, other config/state reads, network, credential resolution, prompts or daemon imports. Verify sensitive originals survive only as retained source or intended configuration values, generated explanations/errors remain value-free, and unchanged legacy files still fail daemon validation without changes to selection/cache/scheduler files.
- [x] 3.3 Update README to describe verbatim preservation, local replacements, commented deprecated originals and sensitive retained comments. Keep no-argument invocation, separate-file redirection, never redirect onto input, exact current-input pass-through, no scheduler support and `/models`; leave runtime errors unchanged.
- [x] 3.4 Add a sanitized realistic legacy fixture modeled on the manually inspected layout, with exact expected output for provider placement, commented model blocks and unchanged MCP sections/comments. Use synthetic values, not private docs/config.toml or swap files; compare both source preservation and parsed active values, including a typical suggestion accepted by current validation.

## 4. Fresh final verification

- [x] 4.1 Run focused preservation tests and relevant existing config/auxiliary-service/rejection tests; after code changes run `ruff check .` and `vulture . vulture_whitelist.py --min-confidence 80`. Before completion run `PATH="$PWD/.venv/bin:$PATH" make check`, `git diff --check` and `openspec validate add-model-config-helper --type change --strict`; record commands, statuses and skips without weakening checks. Show the revised utility output for the user-supplied docs/config.toml only in an explicitly requested manual experiment, without changing or resolving its private values.

### Verification evidence — revised source-preserving renderer, 2026-11-28

- `.venv/bin/pytest tests/test_migrate_model_config.py -q -rs`: exit 0, 169 passed, no skips. Relevant config, auxiliary-service and rejection regression files: exit 0, 414 passed, no skips.
- `ruff check .` and `vulture . vulture_whitelist.py --min-confidence 80`: exit 0.
- `PATH="$PWD/.venv/bin:$PATH" make check`: exit 0 with Python 3.14.6, 6690 passed and the 2 documented baseline skips; all 57 nsjail/Lima tests passed. No new skips.
- `git diff --check` and `openspec validate add-model-config-helper --type change --strict`: exit 0.
- Code review identified and confirmed repairs for full semantic equality, complete deprecated-table subtree preservation and local placement for implicitly declared auxiliary sections. The targeted re-review found no remaining blocker.
- Validation used synthetic fixtures only. No manual experiment against private docs/config.toml was performed during this revised apply.

### Panel-warning follow-up verification — 2026-11-28

- Added same-file stdout refusal covering direct paths, hard links, symlinks and append redirection. It cannot undo shell truncation before execution; README explicitly states that limitation.
- Added narrow ignores for private docs/config.toml and its swap file, fixed inserted provider-group spacing without deleting original whitespace and clarified review guidance for empty preserved default accounts without dropping them.
- `.venv/bin/pytest tests/test_migrate_model_config.py -q -rs`: exit 0, 187 passed, no skips. Relevant regression files: exit 0, 414 passed.
- Architecture and targeted safety review: PASS, with 47 targeted tests passing; this closes the earlier panel's missing architecture coverage.
- `PATH="$PWD/.venv/bin:$PATH" make check`: exit 0, 6708 passed and the same 2 baseline skips; all 57 nsjail/Lima tests passed.
- `ruff check .`, exact `vulture . vulture_whitelist.py --min-confidence 80`, `git diff --check`, strict OpenSpec validation and `git check-ignore -v -- docs/config.toml docs/.config.toml.swp`: exit 0.
- No private config contents were read, and no dependencies, commits or merges were introduced.

### Historical evidence — previous renderer only

The earlier checked-off output/documentation/verification work used whole-file semantic serialization and does not establish the revised line-preservation requirements. At revision start, only unchanged behavior in 1.1–1.4 remained completed; subsequent completion is supported by the fresh evidence above.

- The previous renderer's recorded validation had 112 focused helper tests and 526 combined config/auxiliary-service/rejection tests passing; its full-suite run had 6633 passed and the 2 documented baseline skips, including 57 passing nsjail/Lima tests. Later diagnostic follow-ups added coverage, but none implemented line preservation.
- The prior `ruff`, exact `vulture`, `git diff --check` and strict OpenSpec validation commands exited 0. Fresh evidence is required after the planned implementation changes.
- Use the project virtualenv for full checks: global pytest previously selected Ollama 0.6.0 without `Client.close`, whereas the project virtualenv used Ollama 0.6.2. No dependency changes or relaxed checks are authorized by this update.
