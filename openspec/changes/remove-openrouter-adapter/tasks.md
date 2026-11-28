## Ground rules

- Work on a feature branch, never on `main`, after the proposal is on `main`. Red = corrected tests fail; green = removing `openrouter` from code makes them pass. No new tests.
- Do not touch `migrate_model_config.py`, `tests/test_migrate_model_config.py`, the model-config-helper spec, or the `openrouter` connection-id string in `tests/test_spawn_agent.py`.

## 1. Correct tests (RED)

- [ ] 1.1 Config, registry, cache tests: expected provider-type messages become "openai, anthropic, google, ollama" (`tests/test_config_schema.py`); replace `openrouter` adapter fixtures with `openai` in `tests/test_model_registry.py`, `tests/test_model_settings.py`, `tests/test_model_records.py`, `tests/test_model_catalog_prompt_view.py`, `tests/test_embedding_explicit_5_1.py`.
- [ ] 1.2 Discovery tests (`tests/test_model_discovery.py`): delete OpenRouter-only behaviour tests (`links.next` paging, OpenRouter metadata parsing); switch remaining `openrouter` cases to `openai` (with `base_url = "https://openrouter.ai/api/v1"` where an origin/URL is asserted) or to another existing adapter where the case needs paging.
- [ ] 1.3 Client and fixture tests: replace `openrouter` with `openai` + `base_url = "https://openrouter.ai/api/v1"` (or drop the duplicate parametrization) in `tests/test_request_fields_6_3.py` (`test_openrouter_origin_and_credentials_unchanged` is converted to `openai` + OpenRouter base_url, not dropped), `tests/test_run_model_client.py`, `tests/test_native_tool_contract.py`, `tests/test_graph_model_budget.py`, `tests/run_model_fixtures.py`, `tests/test_active_model_resume_transport.py`, `tests/test_client_error_contract.py`, `tests/test_compaction_threshold_6_2.py`, `tests/test_react_loop_bounded_retry.py`. Run the edited files: most stay green; red is expected in the config-schema message tests.

## 2. Remove openrouter (GREEN)

- [ ] 2.1 Remove `openrouter` from `config_schema.py`, `model_registry.py`, `model_settings.py`, `model_discovery.py`, `llm_client.py`, `embedding_client.py` (all branches, defaults, sets, docstring). Run the task 1 test files green.

## 3. Docs

- [ ] 3.1 README, `config.toml.example`, `ARCHITECTURE.md`, `MEMORY.md`, `AGENTS.md`, comments in `providers/_errors.py`: drop `openrouter` as a type; show OpenRouter as `type = "openai"` with an explicit `base_url`.

## 4. Verify

- [ ] 4.1 `make check` green (ruff, vulture, full suite, zero new skips); `rg -i openrouter` shows only allowed leftovers (out-of-scope files above, archived changes, docs examples, data prose); `openspec validate remove-openrouter-adapter --strict`.
