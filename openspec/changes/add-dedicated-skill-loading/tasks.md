<!--
Decision gate satisfied on 2026-12-22: the user ratified ADR-0059 and the
design defaults, including the compaction budget trade-off. This approval
does not authorize a commit or /opsx-apply.

Git gates (not implementation tasks): before apply, the exact approved
planning artifacts, including ADR-0059, must be committed on main with
explicit user approval. Apply runs on a dedicated feature branch or worktree,
not on main. Do not commit or merge without explicit user approval.
Archive only from main after the implementation has been merged there.

Rules for every group: test-first (write failing tests, confirm red, then
implement to green). After each code change run `ruff check .` and
`vulture . vulture_whitelist.py --min-confidence 80`. Run only the explicit
no-VM allowlist (group 11). Never `pytest tests` or `make test` (Lima fixture).
Spec references: SA = specs/skill-activation, BTE = specs/builtin-tool-execution,
SPR = specs/skill-path-resolution.
-->

## 1. Registration and exact-ID dispatch (BTE; SA "exact registry ID", "deferred without I/O")

- [x] 1.1 Red: in `tests/test_builtin_dispatch_routing.py`, assert `skill_load` is enumerated (24 built-ins) and the confirmation-capable set is exactly the nine listed in BTE; update the existing count assertions in `tests/test_native_tool_contract.py`, `tests/test_native_integrity_6_7.py`, `tests/test_agent_runtime_characterization.py`, `tests/test_agent_runtime_skeleton.py` and `tests/test_schemas_sync.py` only where they encode 23/eight
- [x] 1.2 Red: new `tests/test_skill_load_dispatch.py`: unknown/empty/case-variant ID is refused, lists available IDs, does no policy call, gate call or file open, and records nothing; a known ID returns the `deferred` disposition with no policy, gate or file I/O
- [x] 1.3 Green: add the `skill_load` descriptor and schema (`builtin_tools/descriptors.py`, `builtin_tools/schemas.py`), the handler in new `builtin_tools/skills.py` (exact `SkillRegistry.get`) and facade routing in `builtin_executor.py`; add the `deferred` disposition to the execution-disposition set and update `tests/test_execution_disposition.py`
- [x] 1.4 Green: the executor stages the call's log context for a deferred outcome and defers TOOL_END the way `requires_confirmation` does; update `vulture_whitelist.py` if needed

## 2. Loop state, placeholder and shared helpers (design D1, D4)

- [x] 2.1 Red: new `tests/test_skill_load_pending.py`: dispatching a known ID writes one placeholder result through the normal sink (native pair valid under `validate_native_history`; JSON plain user message), records one `_PendingLoad` in dispatch order and skips count, trace and doom-loop bookkeeping at dispatch
- [x] 2.2 Green: add `pending_skill_loads` and `skill_activations` to `_LoopState`, make sure `_save_recovery_checkpoint` does not serialize them, and recognize the `deferred` disposition in `_dispatch_action`
- [x] 2.3 Red/green: extract `_await_tool_confirmation` from `_dispatch_tool` (`react_loop.py:2548-2568`) and `_record_tool_outcome` from `_dispatch_action` (`react_loop.py:1621-1637` plus the doom-loop check) with no behaviour change; the existing `tests/test_react_loop.py`, `tests/test_doom_loop.py`, `tests/test_confirmation_retry.py`, `tests/test_vision_query_confirm.py` and `tests/test_p1_subagent_confirm.py` stay green

## 3. Full-load authorization and grants (SA "existing read policy", "existing lifecycle", "denial"; design D2, D8)

- [x] 3.1 Red: new `tests/test_skill_load_authorization.py`:
  - missing policy refuses with no read;
  - prohibited path refuses;
  - allowed path reads without confirmation;
  - unrecognised path proceeds on a covering `skill_load` grant;
  - unrecognised path with only a `file_read` grant requires confirmation;
  - scheduled run is denied without consulting grants or prompting;
  - depth ≥ 1 uses the headless bridge;
  - authorization never exceeds what `file_read` allows for the same realpath
- [x] 3.2 Red: denial and timeout parity. The outcome and `_operator_cancelled` signal equal a denied `file_read` confirmation, and no activation is recorded
- [x] 3.3 Red: grants. A Till /reset approval records a session `("skill_load", dir)` grant and Confirm records a prompt grant, via `tests/test_telegram_callbacks_d8.py` and `tests/test_subagent_confirm_grants.py`. The Confirm / Till /reset / Deny buttons are offered for `skill_load` (`tests/test_telegram_interface_d8.py`)
- [x] 3.4 Green: implement `resolve_skill_load` full path in the executor: realpath of `skill_md_path`, `FileTools._gate(real, "read", "skill_load", ...)`, full read with no `max_bytes` window, activation header plus body, and the `zone_path` passed so grant buttons apply

## 4. Path substitution for skill_load (SPR)

- [x] 4.1 Red: in `tests/test_skill_path_resolution.py`, Tier 1 and Tier 2 substitution in `skill_load` output, rooted at `Skill.path` (including a symlinked registry directory), with prose left unchanged; the existing `file_read` cases stay unchanged and do not activate
- [x] 4.2 Green: reuse `_expand_skill_paths(body, skill.path)` in the full-load path

## 5. Resolution, reuse and intact verification (SA "tied to one result", "short result without I/O", "post-compaction request"; design D3, D4, D5)

- [x] 5.1 Red: new `tests/test_skill_load_reuse.py`:
  - an intact same-ID activation with an allowed path resolves SHORT, with no file open, no gate prompt and no confirmation;
  - an expired prompt grant forces the full path;
  - a denied, refused, failed or not-completed load records no activation;
  - `file_read` of SKILL.md never creates, consumes or satisfies an activation;
  - an activation is set only when the inserted content equals the full text
- [x] 5.2 Red: multiple loads resolve in dispatch order, and a same-ID later entry may go SHORT against an earlier entry resolved FULL in the same pass
- [x] 5.3 Green: implement the pre-compaction (stage A) and post-compaction (stage C) resolution in `_run_single_step`, the D3 non-prompting re-check, and activation-record creation tied to `result_ref` identity plus expected content
- [x] 5.4 Red/green: the send-time assertion in `_request_turn` that pending is empty and every SHORT entry's activation is intact in the chosen outgoing list

## 6. Compaction, remap and pruning (SA "retained tail", "post-compaction request"; design D4, D5, D7)

- [x] 6.1 Red, in `tests/test_skill_load_compaction.py`:
  - a pending entry inside ADR-0043's retained tail stays pending through compaction, and the summary prompt input contains no placeholder;
  - an entry forced outside the tail (test-constructed) is resolved FULL before compaction
- [x] 6.2 Red: compaction that summarizes the earlier activation demotes the pending entry to FULL in the current result, and the record is pruned
- [x] 6.3 Red: repeated compactions across several steps prune summarized records and keep intact ones (identity retained). A record whose message is replaced or altered is dropped, and any other reassignment of `state.messages` drops all records
- [x] 6.4 Green: implement pruning after compaction publication and the remap after `state.messages = turn.linearized_messages`, checking position, content and converted role
- [x] 6.5 Red: budget behaviour. A stage-C demotion is not re-compacted in the same step, and the next step's estimate includes the body (`tests/test_context_manager.py` unchanged; new cases in `tests/test_skill_load_compaction.py`)

## 7. Native, JSON, fallback and retry (SA "never sent", "post-compaction request")

- [x] 7.1 Red, in `tests/test_skill_load_wire.py` (using `tests/execution_harness.py` `ScriptedLLM` / `NativeScriptedLLM`):
  - native send, JSON-mode send, and the native `NotImplementedError` fallback to linearized history never carry a placeholder;
  - an activation survives the fallback and resolves SHORT when the re-check passes;
  - SHORT reuse works in JSON mode
- [x] 7.2 Red: transient-error and empty-response retries resend identical resolved content and never re-resolve or re-prompt (`tests/test_react_loop_bounded_retry.py` stays green)
- [x] 7.3 Green: fix any gaps found by 7.1–7.2

## 8. Exit finalization, checkpoints and resume (SA "finalized on exit", "never persisted or restored"; design D6, D10)

- [x] 8.1 Red, in `tests/test_skill_load_finalize.py`:
  - a retryable failure during request preparation saves a checkpoint whose history holds the not-completed text in a valid native pair;
  - the same holds for a `_request_turn` failure;
  - no checkpoint ever contains the placeholder or any activation field
- [x] 8.2 Red: cancellation before resolution, operator stop, MCP latch, `LLMCancelledError` from preparation, and unexpected exceptions each finalize every pending entry before return. Persisted short-term history holds the fixed text. The inactivity early return keeps entries pending
- [x] 8.3 Red: `/resume` from a checkpoint containing a full activation, a fresh run with persisted history, and a sub-agent with the parent active all resolve FULL (`tests/test_agent_controller_resume.py`, `tests/test_resume_command.py`, plus new cases)
- [x] 8.4 Green: implement `_finalize_pending_skill_loads` and call it at the top of `_handle_llm_error`, on early returns and in `_react_loop_owned` cleanup

## 9. Lifecycle logging (SA "one lifecycle span"; BTE)

- [x] 9.1 Red, in `tests/test_skill_load_logging.py`:
  - every call closes exactly once with the dispatch `call_id`, `step` and run identity: SHORT or FULL with TOOL_END, and the tool is counted once;
  - denial, timeout, run cancellation and operator stop close with a cancelled TOOL_END (`cancelled = true`, `exit_code = -1`, `dur_ms` from deferral) and no TOOL_FAILED;
  - a non-cancelled incomplete exit closes with TOOL_FAILED (`dur_ms`, `exit_code`, `error_type`, non-empty `err`)
- [x] 9.2 Green: wire the span closing in phase 2 and in finalization, and set the TOOL_END `outcome` mapping for the `deferred` disposition as ratified at the decision gate

## 10. Prompt guidance and documentation (SA "prompt guidance")

- [x] 10.1 Red: new cases in `tests/test_prompt_builder_results_recall.py` (or a new `tests/test_format_skills.py`). The skills section lists `id — description` and points to `skill_load(id)`, with no instruction to read SKILL.md via `file_read`. Update `tests/test_prompt_wording_drift.py` if it pins the old line
- [x] 10.2 Green: update `prompt_builder.format_skills` and the built-in tool description lines in `prompt_builder.py`
- [x] 10.3 Docs: update the `AGENTS.md` key-modules table (`builtin_tools/skills.py`, `skill_load`) and the conventions note on activation, and update the README skill usage section

## 11. Verification

- [x] 11.1 Run the no-VM allowlist only:
  `pytest -v tests/test_builtin_dispatch_routing.py tests/test_native_tool_contract.py tests/test_native_integrity_6_7.py tests/test_agent_runtime_characterization.py tests/test_agent_runtime_skeleton.py tests/test_schemas_sync.py tests/test_execution_disposition.py tests/test_skill_load_dispatch.py tests/test_skill_load_pending.py tests/test_skill_load_authorization.py tests/test_skill_load_reuse.py tests/test_skill_load_compaction.py tests/test_skill_load_wire.py tests/test_skill_load_finalize.py tests/test_skill_load_logging.py tests/test_skill_path_resolution.py tests/test_react_loop.py tests/test_doom_loop.py tests/test_confirmation_retry.py tests/test_vision_query_confirm.py tests/test_p1_subagent_confirm.py tests/test_subagent_confirm_grants.py tests/test_grant_ledger.py tests/test_grant_ledger_veto.py tests/test_pending_confirmations.py tests/test_telegram_callbacks_d8.py tests/test_telegram_interface_d8.py tests/test_context_manager.py tests/test_react_loop_bounded_retry.py tests/test_checkpoint_store.py tests/test_agent_controller_resume.py tests/test_resume_command.py tests/test_cancellation_logging_6_7_prereq.py tests/test_log_correlation.py tests/test_prompt_builder_results_recall.py tests/test_prompt_wording_drift.py tests/test_prompt_loader.py`
  Add `tests/test_format_skills.py` if 10.1 creates it. Report zero new skips.
- [x] 11.2 Run `ruff check .` and `vulture . vulture_whitelist.py --min-confidence 80`; both clean
- [x] 11.3 Run `openspec validate add-dedicated-skill-loading --type change --strict`; it must report valid
- [x] 11.4 A full `make check` (VM-backed) runs only with explicit user approval for that run; otherwise record that it was not run
  - Not run: VM execution was not authorized.
