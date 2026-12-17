# Error-cause sweep notes (tasks 9.x, design D8)

Each section lists every `except` site in the task's modules that catches an
exception, with its disposition. Rules checked (design D8): no silent code
collapse; a structured WARNING before an exception conversion; `error_type`
and message (or, where the contract forbids the message, `error_type`,
`http_status` and cause class) on handled-and-continued failures; facts as
fields.

Dispositions:

- **ok-raise**: re-raised or converted to a safe error whose closing record
  already carries the cause (no handled-and-continued path).
- **ok-predicate**: a validity/parse probe returning a fallback value; not a
  failure of work.
- **ok-logged**: already logs a structured record meeting D8.
- **fixed**: violated D8; fixed with the named test.

## 9.1 `llm_client.py`, `embedding_client.py`

| Site | What it catches | Disposition | Evidence |
|---|---|---|---|
| `llm_client.py` `_is_official_ollama_url` (`except ValueError`) | URL parse in a validity predicate | ok-predicate | — |
| `llm_client.py` `_logged_chat_invocation` (`except _LLM_CHAT_ERRORS`) | provider failure of one chat request | ok-logged: LLM_FAILED with `error_type`, `http_status`, fixed `err` category (task 7.2) | `tests/test_llm_lifecycle_logging.py::TestLLMFailed` |
| `llm_client.py` `_invoke_provider` Ollama tools JSON (`except (TypeError, ValueError, OverflowError)`) | invalid tool definitions | ok-raise: `LLMPermanentError`, closed by LLM_FAILED | — |
| `llm_client.py` `_send_json` (`except httpx.HTTPStatusError` / `httpx.HTTPError`) | HTTP failure | ok-raise: sanitized error keeps class (timeout/connect/network) and status; closed by LLM_FAILED. Provider text is forbidden by the client contract | `tests/test_client_error_contract.py` |
| `llm_client.py` `_raise_sanitized_status` (`except (ValueError, TypeError)`) | non-JSON error body | ok-predicate: body classification fallback | — |
| `llm_client.py` Ollama transport request checks (`except (json.JSONDecodeError, UnicodeDecodeError, TypeError)` ×2) | malformed SDK request | ok-raise: `LLMPermanentError`, closed by LLM_FAILED | — |
| `llm_client.py` Ollama transport send (`except httpx.HTTPError` / `TimeoutError` / `ConnectionError`) | transport failure | ok-raise: safe httpx error of the same kind; closed by LLM_FAILED | — |
| `embedding_client.py` `__init__` (`except ValueError` / `except Exception`) | settings or credential failure; client degrades | fixed: the client records `unavailable_error_type`; the startup warning in `main.py` (`_warn_embeddings_unavailable`) carries `error_type` and the fixed reason in `err` | `tests/test_embedding_client.py::test_settings_failure_exposes_error_type`, `tests/test_main.py::TestEmbeddingsUnavailableWarning` |
| `embedding_client.py` `_request` (`except Exception`) | provider request failure converted to `EmbeddingUnavailableError` | fixed: WARNING `Embedding request failed` with `error_type`, `http_status`, `provider`; no message (URLs can carry the Google key) | `tests/test_embedding_client.py::test_request_failure_logs_cause_status_without_message` |
| `embedding_client.py` `_resolve_credential` (`except Exception`) | credential reference resolution converted to `ValueError` | fixed: WARNING `Embedding credential could not be resolved` with `error_type` only (the message can contain the source value) | `tests/test_embedding_client.py::test_credential_resolution_failure_logs_cause_class_only` |
| `embedding_client.py` `_validate_endpoint` (`except ValueError`) | URL parse in a validity check | ok-predicate | — |

## 9.2 `model_discovery.py` (remaining sites), `model_registry.py`

| Site | Catch | Disposition | Evidence |
|---|---|---|---|
| model_discovery.py:116 `_provider_id` | `ModelSettingsError` → `invalid_connection` | ok-raise (fixed code; surfaced by the refresh failure record) | existing discovery tests |
| model_discovery.py:135/137 `fetch` | `ModelDiscoveryError` re-raise; `Exception` → `_request_failed` | ok-logged (task 8.x WARNING with provider/cause/http_status) | test_model_discovery |
| model_discovery.py:204/206 `_fetch_pages` | same as above | ok-logged | test_model_discovery |
| model_discovery.py:296 `_record` identity | `ModelSettingsError` → `invalid_response` | ok-raise | existing |
| model_discovery.py:326 `_bounded_presentation` | `StopIteration` | ok-predicate (iteration control) | n/a |
| model_discovery.py:387 `_safe_response_string` | `ModelSettingsError` → `invalid_response` | ok-raise | existing |
| model_discovery.py:438 `_is_official_ollama_url` | `TypeError/ValueError` → False | ok-predicate | n/a |
| model_discovery.py:451 `_timestamp` | `Exception` → `clock_failed` | ok-raise | existing |
| model_registry.py `__init__` cache load | `OSError/ValueError` → settings code, continue | fixed: WARNING "Model catalog cache load failed" `error_type`, `code` | test_settings_load_failure_records_cause_class |
| model_registry.py `select` preference write | → `malformed_selector`/`persistence_failed` | ok-raise (user-facing code) | existing |
| model_registry.py `set_effort` | → `persistence_failed` | ok-raise | existing |
| model_registry.py `_pin` credential | → `credential_resolution_failed` | ok-raise; existing contract forbids a registry WARNING on admission (caller logs the code) | test_scheduled_admission_rejects_unusable_credential_resolution_without_fallback |
| model_registry.py `refresh` public catalog | `Exception`, continue | fixed: `error_type` added (class only) | test_public_catalog_refresh_failure_records_cause_class |
| model_registry.py `refresh` credential | `Exception` → outcome code, continue | fixed: WARNING `provider`, `error_type` | test_refresh_credential_failure_records_cause_class |
| model_registry.py `refresh` discovery `OSError/ValueError/RuntimeError` | → `RefreshFailure` | ok-logged (main `_log_catalog_refresh_failure`) | test_main |
| model_registry.py `refresh` `AttributeError/TypeError/KeyError` | → `invalid_inventory`, continue | fixed: WARNING "Model inventory rejected" `provider`, `error_type` | test_refresh_invalid_inventory_records_cause_class |
| model_registry.py `refresh` candidate validation | → `invalid_inventory`, continue | fixed: WARNING `error_type` | test_refresh_candidate_validation_failure_records_cause_class |
| model_registry.py `refresh` cache write | → `persistence_failed`, continue | fixed: WARNING `error_type` | test_refresh_cache_write_failure_records_cause_class |
| model_registry.py `_resolved_connection_matches`, `_safe_catalog_text` (JSON decode), `_valid_timestamp` | → bool | ok-predicate | n/a |

Registry failure records never carry `err`: causes may include credential, path or provider detail.

## 9.3 `mcp_client.py`

All handled failures now go through `_log_mcp_failure` → `agent_logging.log_failure` (constant message, `server`, `error_type`, `err`). Messages that previously interpolated the exception now carry it only as `err`.

| Site | Catch | Disposition | Evidence |
|---|---|---|---|
| `_SdkClientWrapper.connect` timeout | `TimeoutError` → fixed text, `[]` | ok-logged (fixed text, no cause object) | existing |
| `_SdkClientWrapper.connect` | `Exception` → `[]` | fixed (ERROR) | test_connect_failure_records_error_type_and_err |
| `call_tool` enqueue | `RuntimeError` → refused outcome | ok-raise (outcome carries the error to the tool lifecycle) | existing |
| `_await_outcome` | `TimeoutError` → `continue` | ok-predicate (wait loop) | n/a |
| `close` | `RuntimeError` → debug "loop already closed" | ok-logged (expected state) | n/a |
| `_drain_queue` | `QueueEmpty` → break | ok-predicate | n/a |
| `_session_runner` | `Exception` before ready → `set_exception` | ok-raise (reported by `connect`) | test_connect_failure_records_error_type_and_err |
| `_session_runner` after ready | `Exception` → session error | fixed (ERROR) | test_session_error_after_ready_records_error_type |
| `_run_session` call handling | `TimeoutError`/`Exception` → uncertain outcome | ok-logged (outcome → TOOL_FAILED with `error_type`) | existing react/tool lifecycle tests |
| `revoke_server` token unlink, close | `OSError`/`Exception`, continue | fixed | test_revoke_failures_record_error_type |
| `_stop_loop` loop close | `Exception: pass` (silent) | fixed (DEBUG) | test_stop_loop_close_failure_is_recorded |
| `close_all` wrapper close | `Exception`, continue | fixed | test_close_all_close_error_records_error_type |
| `close_all` cancel-wait | `Exception: pass` (silent) | fixed | test_close_all_cancel_wait_failure_is_recorded |
| `list_resources`/`read_resource`/`list_prompts`/`get_prompt` | `Exception` → empty | fixed | test_resource_and_prompt_failures_record_error_type[4] |
| `set_enabled` connect-window close | `Exception: pass` (silent) | fixed (same helper as the disable path) | per-site test, see Verification-gap closure |
| `set_enabled` disable close | `Exception: pass` (silent) | fixed | test_disable_close_error_records_error_type |
| `start_oauth_flow` timeout | fixed text | ok-logged | existing |
| `start_oauth_flow` | `Exception` → error dict | fixed | test_oauth_flow_error_records_error_type |
| `_extract_first_tool_name` SSE frame | JSON error → `continue` | ok-predicate (skip non-JSON frames) | n/a |
| `_extract_first_tool_name` body | JSON error → `None` | fixed (DEBUG) | test_probe_tools_list_parse_error_records_error_type (added after the fix, not red-first) |
| `_probe_oauth_challenge` | `Exception` → error tuple | fixed | test_mcp_oauth_probe.py 4 tests (now `error_type == "ConnectError"`) |
| `_run_oauth_flow` probe task | exception → fallback | fixed | per-site test, see Verification-gap closure |
| `_wait_ready_or_cancel` | returns `str(exc)` | ok-raise (caller logs/returns it) | existing |
| `_run_oauth_flow` | `Exception` → error dict | fixed | per-site test, see Verification-gap closure |
| `_run_oauth_flow` callback stop | `Exception`, continue | fixed | per-site test, see Verification-gap closure |

## 9.4 `mcp_oauth.py`, `tool_registry.py`

`tool_registry.py` has no `except` sites. In `mcp_oauth.py`, handled failures go through `_log_oauth_failure` → `log_failure`. Token-store content errors (file parse, token data, client_info, oauth_metadata) are class-only (`with_message=False`): parser messages can quote stored credential material.

| Site | Catch | Disposition | Evidence |
|---|---|---|---|
| `FileTokenStorage._read_file` | `OSError/JSONDecodeError` → None | fixed (class only) | test_mcp_oauth_d8::test_corrupt_token_file_records_error_type_only |
| `_atomic_write` | `BaseException` → WARNING then re-raise | fixed (`error_type`, `err`, `path`) | test_token_write_failure_records_error_type_before_reraise |
| `_atomic_write` tmp unlink | `OSError: pass` | ok-predicate (best-effort cleanup; original error logged and re-raised) | n/a |
| `get_tokens` | `KeyError/TypeError` → None | fixed (class only) | test_malformed_token_data_records_error_type_only |
| `get_tokens` / `token_status` `issued_at` | → "unknown"/None | ok-predicate (diagnostic display) | test_mcp_oauth_logging |
| `get_client_info` | `TypeError/ValueError` → pre-seed | fixed (class only) | test_malformed_client_info_records_error_type_only; test_mcp_oauth::test_malformed_cached_client_info_falls_back_to_pre_seed |
| `get_oauth_metadata` | `TypeError/ValueError` → None | fixed (class only) | test_malformed_oauth_metadata_records_error_type_only; test_mcp_oauth::test_malformed_block_warns_and_returns_none |
| `_handle_token_response` metadata persist | `Exception`, continue | fixed (`error_type`) | test_mcp_oauth::test_metadata_persist_failure_does_not_abort_completed_exchange |
| `CallbackServer.start` | `OSError` → `OSError` with context | ok-raise | existing |
| `CallbackServer._handle` | `Exception`, continue | fixed | test_callback_handler_error_records_error_type |
| `_handle` `wait_closed` | `OSError: pass` | ok-predicate (peer already gone) | n/a |
| redirect handler `on_non_interactive` | `Exception` → ERROR, continue | fixed (`error_type`, traceback kept) | test_mcp_oauth::test_redirect_handler_non_interactive_callback_exception_still_raises |
| redirect handler cb_server stop | `Exception` → DEBUG | fixed (`error_type`) | per-site test, see Verification-gap closure |
| redirect handler Telegram delivery | `Exception` → DEBUG then re-raise | fixed (`error_type`) | per-site test, see Verification-gap closure |

## 9.5 `scheduler.py`

Handled failures go through `_log_sched_failure` → `log_failure`. Sites that were class-only for privacy stay `with_message=False`.

| Site | Disposition | Evidence |
|---|---|---|
| `_read_scheduler_file` read / parse | fixed (class only; `path`, `line` when known) | test_scheduler_d8 (2 tests) |
| `_read_input` `OSError` → None | ok-predicate (caller treats it as unreadable) | existing |
| `JobExecutionLog._read_entries` / `_write` | fixed | test_scheduler_d8 (2 tests) |
| `_read_entries` per-line JSON | ok-predicate (skip a corrupt line) | n/a |
| `_write` tmp unlink | ok-predicate (best-effort cleanup; failure already logged) | n/a |
| `__init__` state dir | fixed (class only, `path`) | per-site test, see Verification-gap closure |
| `_register_job` cron parse (`croniter(expr, now)`) | fixed: local parser diagnostic keeps `err` (approved split) | test_scheduler_failure_classification::test_invalid_cron_registration_logs_job_error_type_and_message |
| `_register_job` driver `get_next` | fixed: class only (approved split) | test_scheduler_d8::test_driver_registration_failure_logs_class_only; test_scheduler_notice_visibility::test_cron_registration_error_is_safe_visible[*] |
| `start` per-job `except Exception` (external driver) | fixed: class only | test_scheduler_d8::test_external_registration_exception_logs_class_only |
| `_quiesce_registrations_locked` | fixed (class only) | test_quiesce_failure_records_error_type |
| `_send_load_notice` | fixed (class only) | per-site test, see Verification-gap closure |
| `run_now` `RuntimeError` | fixed (ERROR, `job`) | per-site test, see Verification-gap closure |
| `_deliver_result_notice` | fixed | test_result_notice_delivery_failure_records_error_type |
| `_spawn_scheduled_run` `LLMCancelledError` / `Exception` | ok by contract: nothing derived from the exception may be logged | existing |
| `_process_pending_commands` read / per-command | fixed (`action`, `job`; the command dump is no longer logged) | test_scheduler_d8 (2 tests) |
| `_save_state_locked` OSError / serialize / tmp cleanup | fixed (serialize stays class only) | test_state_save_failure_records_error_type; test_scheduler_state_projection::test_state_write_fault_is_contained |
| `_load_state` | fixed | test_state_load_failure_records_error_type |
| `_prune_backups` | fixed (DEBUG) | per-site test, see Verification-gap closure |
| `_prepare_reload_registrations` `_MutationFailed` | fixed (class only, `job`, `config_error`) | per-site test, see Verification-gap closure |
| `reload` publish fault | ok-logged (class recorded as `publish_fault`, surfaced by the reload result) | existing |
| `_commit_mutation` prepare / publish | fixed (class only) | per-site test, see Verification-gap closure |
| `_prepare_mutation` encode | fixed (`path`, `err`) | per-site test, see Verification-gap closure |
| `_prepare_registration` trigger | fixed (class only, `job`) | per-site test, see Verification-gap closure |
| `_write_scheduler_file_locked` save/sync, tmp cleanup, dir close | fixed (class only) | per-site test, see Verification-gap closure |
| `_poll_until_stopped` next_run / loop iteration | fixed (loop: ERROR with traceback) | per-site test, see Verification-gap closure |
| `_check_long_running_agents` notify | fixed (`agent_id`) | per-site test, see Verification-gap closure |
| validation `ValueError` → error dicts (add/modify/cron) | ok-raise (returned to the caller) | existing |

**Conflict (resolved by the approved split):** `_registration_failed(..., with_message=)` keeps `err` only for the local cron parser's diagnostic (building the `croniter` iterator). External driver faults (`get_next`, and any `Exception` from start-time registration) are class only. With the scheduler test files run together, `test_scheduler_notice_visibility` passes, so no driver text reaches the logs.

## Verification-gap closure (9.3–9.5)

Every site previously marked "no direct test" now has a per-site test:

- 9.3 `mcp_client.py`: connect-window close, probe task error, OAuth flow failure, and callback-server stop are covered in `tests/test_mcp_oauth_d8.py` (`test_connect_window_close_failure_records_error_type`, `test_oauth_probe_task_error_records_error_type`, `test_oauth_flow_failure_and_callback_stop_failure_record_error_type`).
- 9.4 `mcp_oauth.py`: callback-server stop after a non-interactive redirect, and Telegram auth-URL delivery, are covered in `tests/test_mcp_oauth_d8.py`.
- 9.5 `scheduler.py`: every remaining site is covered in `tests/test_scheduler_d8_sites.py` (16 tests: state dir, load notice, run_now thread, prune backups, reload registration, commit prepare/publish, encode, trigger prepare, save/sync/tmp cleanup/dir close, loop iteration, next_run, long-running notice, state tmp cleanup).

These tests were written after the fixes. To show each one detects its fix, all 28 were run in a scratch copy with `mcp_client.py`, `mcp_oauth.py` and `scheduler.py` reset to `git show HEAD:<file>`: 28 failed. Against the working tree, all pass.

## 9.6 `sub_agent_supervisor.py`, `execution_plan.py`

Supervisor failed and cancelled terminal records are now structured: `Sub-agent run failed` / `Sub-agent run cancelled`, with `error_type`, `err`, `label`, `agent_id`, `model` and `elapsed_s`. For a raised failure the cause comes from `classify_failure(exc)`. For a failure result it is `_result_failure`: a structured `{"success": false}` result keeps its own `error_type`/`error`, `mcp_may_have_run` stays as is, and plain text becomes `runtime_failure`. Cancellations use `error_type="cancelled"`. The success path is unchanged.

| Site | Disposition | Evidence |
|---|---|---|
| supervisor `_result_is_failure` JSON | ok-predicate | n/a |
| supervisor admission `ValueError` → error dict | ok-raise (structured refusal to the caller) | existing |
| supervisor submit/accept `BaseException` re-raise sites; `_finalize_terminal` `defer` sites | ok-raise (re-raised after every stage; cancellation contract unchanged) | existing precedence tests |
| supervisor terminal failed (raised / result) and cancelled (run, before start) | fixed | TestTerminalRecordCause (4) |
| supervisor rollback stage | fixed (`stage`, `agent_id`) | TestSupervisorHandledFailureFields::test_rollback_stage_failure |
| supervisor terminal-stage fault (inline future) | fixed: still class only. Kept on stdlib `logger.error` with `extra={"error_type", "agent_id"}` (ExtraAdder), because the logger-failure containment tests patch that logger | test_inline_future_double::test_terminal_fault_emits_one_class_only_diagnostic |
| supervisor diagnostic `except BaseException: pass` | ok by contract (a failing diagnostic must never replace the primary fault) | test_inline_future_double (2) |
| supervisor context save | fixed | test_context_save_failure |
| supervisor cleanup stage / owned cleanup signal | fixed | test_cleanup_stage_failure, test_owned_cleanup_signal_failure |
| supervisor cancelled-entry terminal stage | fixed | test_cancelled_entry_terminal_stage_failure |
| supervisor completion handoff / result_log_cb | fixed | test_completion_handoff_failure, test_result_log_callback_failure |
| supervisor shutdown terminal cleanup | fixed | test_shutdown_terminal_cleanup_failure |
| plan `_run_cleanup_stages` | fixed (`stage`, `context`) | test_cleanup_stage_failure; test_running_agent_visibility::test_close_failure_is_logged_and_contained |
| plan `_report_progress` silent `pass` | fixed (DEBUG) | test_progress_callback_failure |
| plan `_create_runner` / `_execute_runner` | fixed | test_create_runner_failure, test_execute_runner_failure |
| plan `_run_diagnostic` build / run | fixed | test_diagnostic_build_and_run_failures |
| plan step / diagnostic / register `BaseException` re-raise; launch rollback | ok-raise | existing |
| plan grace-cancel silent `pass` | fixed (`phase="grace"`) | test_runner_cancel_failures_in_grace_and_final_sweep |
| plan final-sweep cancel silent `pass` | fixed (`phase="final"`) | test_runner_cancel_failure_in_final_sweep (added after the fix; see the 9.6 check below) |
| plan future raised | fixed | test_step_future_failure |
| plan short-term append | fixed | test_short_term_append_failure |

## 9.7 `react_loop.py`, `context_manager.py`, `agent_controller.py`

Handled failures go through `react_loop._log_handled` / `agent_controller._log_handled` → `log_failure`. Sites whose exception text may carry provider/MCP credentials are class only (`with_message=False`).

| Site | Disposition | Evidence (`tests/test_react_loop_d8.py` unless noted) |
|---|---|---|
| `_format_parent_context` silent `return ""` | fixed (DEBUG, class only) | test_parent_context_format_failure |
| JSON extraction (`parse_action` paths), `_classify_llm_error` body read, `_get_tool_registry_for_grouping` | ok-predicate | n/a |
| `vision_query` LLM failure → failure outcome | ok-logged (tool lifecycle TOOL_FAILED carries `error_type`/`err`) | existing |
| `_save_recovery_checkpoint` `OSError` | fixed | test_recovery_checkpoint_write_failure |
| `_ownerless_tool_defs_by_server` silent fallback | fixed (class only) | test_ownerless_grouping_failure_is_class_only |
| `_tool_defs_by_server_for_context` | fixed (class only, was class-in-prose) | test_ownership_grouping_failure_is_class_only |
| `_assemble_system_prompt` graph memory | fixed (DEBUG) | test_graph_memory_context_failure_records_error_type |
| `_ensure_tool_defs` build failure | fixed (class only) | test_build_tool_definitions_failure_is_class_only |
| `_normalize_shorthand_action` non-JSON args | fixed (`action`, `args_preview`) | test_shorthand_args_parse_failure_records_error_type |
| LLM call failures (`_call_llm` / turn handling) | ok-logged (LLM_FAILED from `llm_client` carries `error_type`/`http_status`; recovery unchanged) | test_llm_lifecycle_logging |
| compaction failure | ok-logged (task 6.6 `_log_compaction_failure`) | test_compaction_failure_6_6 |
| `on_step` callback | fixed (DEBUG, `step`) | test_on_step_callback_failure |
| step tool-def grouping | fixed (class only) | test_step_grouping_failure_is_class_only |
| request preparation | fixed (class only, `category`) | test_request_preparation_failure_is_class_only |
| non-JSON turn `ValueError` | ok-logged (task 6.x step-without-action WARNING) | test_react_loop |
| context snapshot publication (final / continuing step) | fixed (`step`) | test_snapshot_publication_failures_on_final_and_continuing_steps |
| graph memory enqueue | fixed (DEBUG) | test_graph_memory_enqueue_failure |
| milestone notify | fixed (DEBUG, `step`) | test_milestone_notification_failure |
| cancelled-run checkpoint cleanup | fixed | test_cancelled_run_checkpoint_cleanup_failure |
| turn drain: progress, drain call, per-error record, error progress | fixed | test_turn_drain_failures |
| final snapshot publication | fixed | test_final_snapshot_publication_failure |
| `_run_plan` failure | fixed (the user-visible message is unchanged) | test_plan_execution_failure |
| `_finish_run` strategy extraction start | fixed (DEBUG) | test_strategy_extraction_start_failure |
| tool span `except Exception: … raise` | ok-logged (TOOL_FAILED) | test_react_loop |
| `context_manager` `_tool_call_arguments` / history predicates | ok-predicate | n/a |
| `context_manager` summary / candidate → `CompactionFailedError` | ok-raise (logged by react_loop with `error_type`/`err`) | test_compaction_failure_6_6 |
| controller `_announce_model_handoff` | fixed | test_agent_controller_d8::test_model_handoff_notice_failure |
| controller checkpoint ownership | fixed (`trace`) | test_checkpoint_ownership_failure |
| controller malformed resume checkpoint | fixed (`trace`) | test_malformed_resume_checkpoint |
| controller fallback turn drain + per-error record | fixed | test_fallback_turn_drain_failures |
| controller run-owned client close while propagating | fixed | test_run_owned_client_close_failure_while_error_propagates |
| controller summary client close while propagating | fixed | test_summary_client_close_failure_while_error_propagates |
| controller `_chat_summary` → reason | ok-logged (the chat failure itself is LLM_FAILED; the reset fallback warning keeps its reason) | test_manual_compress_7_3 |
| controller `_manual_chat_summary` | ok by contract (SDK failure never inspected or formatted; LLM_FAILED carries the class) | test_manual_compress_7_3 |
| controller reset save / rotate | fixed | test_reset_save_and_rotate_failures |
| controller summary admission | fixed: `error_type` = whitelisted code, else a known kind; `err` = the fixed reason. The untrusted cause class and text are never logged (`test_manual_compress_7_2` canaries) | test_summary_admission_failure_logs_safe_code_only; test_manual_compress_7_2 |
| `SubAgentRunner.close` / `run` | fixed (`model`, `elapsed_s`) | test_sub_agent_runner_close_and_run_failures |
| predicates (`_is_checkpoint_primitive`, `_safe_model_label`, tool names) | ok-predicate | n/a |

The 12 loop-level react_loop tests and the plan final-sweep test were written after the fixes. In a scratch copy with `react_loop._log_handled` and `execution_plan._log_plan_failure` turned into no-ops, all 27 tests in `test_react_loop_d8.py` and `TestPlanHandledFailureFields` failed. Against the working tree, all pass.

Related test changes: `test_main.py::TestRootGraphStartupContainment` and `test_running_agent_visibility` (two tests) now assert the structured records. Their stdlib-`caplog` checks depended on test order: they passed alone and failed in larger batches. These were 9.5/9.6 follow-ups that surfaced here.

## 9.8 Telegram (`telegram_interface.py`, `telegram_commands.py`, `telegram_callbacks.py`, `telegram_mcp_commands.py`)

Each module has a local `_log_ui_failure(msg, exc, level=…, **fields)` that calls `agent_logging.log_failure(…, classify_failure(exc))`. Best-effort UI calls log at DEBUG, and delivery or ownership failures at WARNING or ERROR. Identity fields are integer ids (`user_id`, `chat_id`), `server`, `step`, `path`, or an 8-character `token` prefix that was already logged before this change. Message text, task text and auth URLs are never added as fields.

| Site | Disposition | Test |
|---|---|---|
| callbacks: auth-reject answer, `_ack_query` | fixed (WARNING) | test_telegram_callbacks_d8::test_unauthorized_answer_failure; test_ack_and_expired_llm_edit_failures |
| callbacks: expired `llm_retry:` edit | fixed | test_ack_and_expired_llm_edit_failures |
| callbacks: confirm grant bookkeeping (`token` prefix), confirm edit | fixed | test_confirm_grant_bookkeeping_and_edit_failures |
| callbacks: stale model button, models-refresh unavailable/page-one edit (inside main's `MessageGate`) | fixed; gate ordering unchanged | test_stale_model_button_edit_failure; test_models_refresh_edit_failures |
| callbacks: `/models` nav reject answer, nav page edit (pagination from main) | fixed (test-first) | test_models_nav_reject_answer_failure; test_models_nav_page_edit_failure |
| callbacks: model selection edit | fixed; registry rejection/unexpected stay fixed-label (no cause, by contract) | test_model_selection_edit_failure; test_telegram_models |
| callbacks: effort ack/select/edit | ok by contract (fixed labels only) | test_telegram_effort_callbacks |
| callbacks: mode switch, deferred owner-mismatch/discard/run edits | fixed | test_mode_switch_edit_failure; test_deferred_failures |
| callbacks: sub-agent confirm unavailable/resolved/grant/edit | fixed | test_subagent_confirm_failures |
| callbacks: job details answer, OAuth cancel answers/markup | fixed | test_job_details_answer_failure; test_oauth_cancel_failures |
| commands: worker outcome report, live mode update (was silent), `/show_ctx` build | fixed (test-first) | test_telegram_commands_d8 (3) |
| commands: catalog refresh unexpected error, effort selection | ok by contract (fixed labels) | test_telegram_models; test_telegram_effort_callbacks |
| commands: auth/pairing drops | ok-predicate (no exception) | n/a |
| interface: typing loop, step milestone send/submit, file-progress decode (were silent) | fixed (DEBUG) | test_telegram_interface_d8::test_typing_indicator_failure; test_milestone_send_and_submit_failures; test_file_progress_decode_failure |
| interface: OAuth prompt send (re-raises) | fixed (`server`, `chat_id`; auth URL not logged) | test_telegram_command_surface::test_send_message_failure_logs_warning |
| interface: polling task failed, shutdown step, early owner-drain start | fixed | test_polling_task_failure; test_shutdown_step_failure; test_owner_drain_early_start_failure |
| interface: bot-command registration | fixed | test_register_bot_commands_failure |
| interface: file download | fixed (`user_id`) | test_file_download_failure |
| interface: busy `/resume` reply, busy-session reply, resume announcement, Processing reply | fixed | test_busy_resume_reply_failure; test_busy_session_reply_failure; test_resume_announcement_failure; test_processing_reply_failure |
| interface: turn cleanup while cancelling (cancellation still wins) | fixed (ERROR) | test_turn_cleanup_failure_while_cancelling; test_telegram_session_commands::test_cleanup_error_during_cancellation_is_logged_and_cancellation_wins |
| interface: agent error | fixed (ERROR, `user_id`) | test_agent_error_failure |
| interface: deferred prompt, verbose event (HTML + plain), send file (`path`) | fixed | test_deferred_prompt_failure; test_verbose_event_fallback_and_final_failures; test_send_file_failure |
| interface: update error handler (network timeout, unhandled, user notice) | fixed; network timeout test-first | test_error_handler_network_timeout; test_error_handler_failures |
| interface: `_safe_edit`, `_safe_edit_html`, `_send_safe`, `_safe_reply` (fallback + final) | fixed (DEBUG) | test_safe_edit_*; test_send_safe_*; test_safe_reply_* |
| interface: scheduled notice and the user broadcasts (message, HTML, sub-agent confirm prompt) | fixed (`user_id`) | test_scheduled_notice_send_failure; test_broadcast_send_failure[0-2] |
| `telegram_mcp_commands.py` | no `except` sites | n/a |

Verification: apart from the three command sites and the three pagination/network sites (test-first), every test was written after its fix. In a scratch copy with all three `_log_ui_failure` helpers turned into no-ops, all 44 tests in `test_telegram_{interface,callbacks,commands}_d8.py` failed. Against the working tree, all pass.

Related test changes: `test_telegram_command_surface::test_send_message_failure_logs_warning` and `test_telegram_session_commands::test_cleanup_error_during_cancellation_is_logged_and_cancellation_wins` now assert the structured records. The old checks read stdlib `caplog` message text or `LogRecord.exc_info`. `test_telegram_callbacks_d8::test_models_refresh_edit_failures` now patches main's `_capture_models_catalog`/`_open_catalog_page_one` path.

Observations outside 9.8 scope (no change made):
- Tracebacks are not persisted by either sink. `exc_info=True` passed to `log_failure` is kept as a literal field, and a stdlib `logger.exception` renders only a tuple repr. The chain has no `format_exc_info` processor. This also applies to `exc_info` sites from 9.3, 9.6 and 9.7.
- The `send_oauth_prompt` "app not built" and "transport unavailable" warnings (not exception sites) interpolate the full `auth_url`.

## 9.9 Built-in tools (`builtin_tools/*`)

Each module has a local `_log_tool_failure(msg, exc, *, level, with_message, **fields)` that calls `agent_logging.log_failure`. Any `except` that returns a failed tool result is already classified on its TOOL_FAILED record (error type and `err`, per the "Failed tool result" scenarios), so it is marked ok-result.

| Site | Disposition | Test |
|---|---|---|
| `context_io._save_context` / `_load_context` | fixed (`context_key`; free-text `exc_info` removed) | test_builtin_tools_d8::test_context_save_failure; test_context_load_failure |
| `secrets_log` log_query/log_detail store open | fixed (`tool`, `path`) | test_log_store_open_failure[log_query/log_detail] |
| `secrets_log` log_query/log_detail query | fixed (`tool`, `path`) | test_log_store_query_failure[…] |
| `secrets_log` connection close (was silent) | fixed (DEBUG, `tool`) | test_log_store_close_failure[…] |
| `secrets_log` dump directory create / dump write | fixed (`path`) | test_log_detail_dump_directory_failure; test_log_detail_dump_write_failure |
| `secrets_log` existing-artifact read, tmp cleanup | ok-fallback (falls through to rewrite or cleanup) | n/a |
| `secrets_log` `_vault_value` `ConfigError`, `secret_get` `ConfigError` | ok-result (reported after approval / failed result) | test_log_detail; test_builtin_executor |
| `secrets_log` limit / before_id parsing | ok-predicate (default) | n/a |
| `shell._ShellArtifactLog._write` → disable (was silent) | fixed | test_artifact_write_failure_disables_log |
| `shell._open_shell_log` | fixed | test_artifact_open_failure |
| `shell._finalize_shell_log` relocate | fixed (`path`) | test_artifact_relocate_failure |
| `shell._finalize_shell_log` redaction rewrite (was silent) | fixed (`path`). Behaviour unchanged: the artifact path is still returned without file-level redaction, and read-time redaction still applies | test_artifact_redaction_rewrite_failure |
| `shell._prep_refusal` | fixed, class only (`step`), sanitized by contract | test_prep_refusal_is_class_only |
| `shell._launcher_start_failure` | fixed, class only (`launcher`, sanitized `detail`). The `OSError` string can carry argv or paths, so it is never logged | test_launcher_start_failure_is_sanitized |
| `shell._config_handoff_refusal` | fixed (`err`; already in the tool result) | test_config_handoff_refusal |
| `shell` nsjail config descriptor close | fixed (`fd`) | test_builtin_executor::TestNsjailDescriptorLifecycle::test_close_error_is_logged_not_raised (converted to the structured record) |
| `shell` pipe/select/kill/process-group teardown, artifact chmod/unlink/close cleanup, `TimeoutExpired` waits | ok-expected (process already exited or cleanup is best effort; per-call DEBUG would only add noise) | test_builtin_executor |
| `shell` prelaunch render/argv refusal, `NsjailConfigHandoffError`, launcher `OSError` | ok-result plus the refusal loggers above | test_builtin_executor |
| `files.*` `PermissionError`/`OSError` → failed result; `context_lines` / `occurrence` / `max_bytes` parsing | ok-result / ok-predicate | test_builtin_executor |
| `memory.*` failed results; `memory_write` JSON value parse | ok-result / ok-predicate | test_builtin_executor |
| `agents.*` `ValueError` / `SupervisorStoppingError` → failed result; context payload and timeout parsing | ok-result / ok-predicate | test_spawn_agent; test_builtin_executor |
| `schedule.*` `ValueError` → failed result / re-raise with context | ok-result / ok-raise | test_schedule_tool_surface |
| `text_utils` decode predicates (`_Undecidable`, `UnicodeError`) | ok-predicate (fail-closed redaction) | test_secret_masking |
| `context_io`, `descriptors`, `schemas`, `patterns`, `logquery_helpers` other code | no `except` sites | n/a |

Verification: the 17 tests in `test_builtin_tools_d8.py` were written first and failed on missing records. The descriptor-close test was converted after its fix. In a scratch copy with all three `_log_tool_failure` helpers turned into no-ops, all 18 tests failed. Against the working tree, all pass.
