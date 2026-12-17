## proposal Round 1 — 2026-12-12 
### 🔴 Fixed
### 🔴 Outstanding
 - **Missing modified capability `runtime-log-introspection`.** The change modifies `log_query`/`log_detail` behaviour: the audit line is removed, their records are marked `introspection = 1`, their args are logged as a fingerprint plus row count, `row_to_record` merges the new columns into results (output shape changes), and `_current_vault_secrets` switches read-time redaction to the snapshot (brief §Vault readers). Today the spec says redaction is "vault-redacted at ingestion" (spec :127). Add it under Modified, or state in the proposal why its contract is unchanged.
 - **Contradiction with `vault-runtime-lookup` is not named.** Its rule (spec :14) says "requires user confirmation BEFORE consulting the vault"; scenario "Vault is NOT consulted before confirmation" (:40-45). Returning `[values]` keys without confirmation means the section has to be looked up before confirmation. The proposal must say explicitly that this rule and scenario are modified or removed.
 - **Contradiction with `secure-secret-resolution` is not named.** "Vault supports arbitrary string values … the application does not inspect or validate them" (:40-42) conflicts with the new table, section and uniqueness validation. The proposal also drops the brief's rule that a **non-string value stops startup** ("Any other table … or non-string value"). Today `main.py:_read_vault_secrets` tolerates those values (`require_all_strings=False`) and degrades best-effort. Both should be listed as BREAKING.
 - **`structured-event-logging` rule "closed at its ten core members" (spec :60).** The proposal does change it to eleven. It should also name the rule as amended and mark the change as visible to consumers that enumerate `event_type`. Also: the spec's redaction rule ("sources known values from the agent-scoped vault", :112) narrows to `[secrets]` only, with a 6-character minimum. That narrowing is a behaviour reduction for `[values]`/short keys and should be called out.
 - **Missing masking commitment from the brief:** values in free-form config maps (MCP `env`, `headers`) are all treated as secrets, and there is a name-pattern check that forces credential tagging (with an allowlist). The proposal only says "config fields declared as credentials".
 - **`sqlite-log-store` spec :11** lists `exit` among the `extra` fields and fixes the wide-column set. The BREAKING rename `exit` → `exit_code` (now a column) is marked; the proposal should state that this requirement's column list and the "Indexed lookups" requirement (:36) are modified.
### 🟡 Suggestions
 - Check whether `provider-credential-inheritance` (provider credential resolution reads the vault at `config_schema.py` ~1457), `shell-env-management` (shell masking source) and `builtin-tool-execution` (the dispatcher generates `call_id` and sets `introspection`) have spec-level vault, masking or dispatcher text that changes. These were not inspected in depth.
 - No contradiction was found in `scheduled-job-execution`, `sub-agent-supervision`, `execution-planning`, `session-log-management`, `telegram-command-surface`, `log-store-backfill`, `mcp-oauth-flow` or `provider-model-catalog`: none of them specifies the removed prose lines, the OAuth "tokens written" line or `discovery_failed`. Mention `parent_call_id` binding for sub-agent/plan runs under `structured-event-logging` only.
 - STEP_* at DEBUG: say whether the store sink keeps DEBUG records. If it does not, `event_type=STEP_BEGIN` filters return nothing (an operator-visible behaviour change).
 - Lifecycle summary: RUN_BEGIN/END omit `model`, `provider`, `goal`, `job`, `steps`, `dur_ms`; LLM_FAILED omits `dur_ms`; TOOL_END omits `cancelled`. This is acceptable at proposal level, but list "full field set in design/spec".
 - Analysis value: there is no `server` column for MCP tool failures, so "failures by MCP server" depends on parsing tool names. Run `outcome` sits in `extra`, so "failed runs" needs `json_extract`. There is no explicit process-start record (version, config summary) for "what happened at last startup": `boot_id` plus the digest covers warnings only. The `error_type` vocabulary (exception class or provider code?) is undefined. Consider these for the design.
 - Digest wording: proposal says "paired Telegram users", the brief says "allowed users". Pick one term, and state the no-message cases (no warnings; Telegram disabled) and the post-masking capture.
 - Operator usability: give an example of the startup error text for an invalid vault layout and the legacy-migration warning (they are user-visible).
 - Code claims checked and accurate: `model_discovery.py:100-101` (`except Exception → provider_request_failed from None`); `model_registry.py:702-705` (collapse to `discovery_failed`); `main.py:269-283` (best-effort re-read); `sqlite_log.py` schema (11 columns; indexes on ts/trace/prompt_id/agent plus partial event_type); `llm_client._logged_chat_invocation` exists (:414).

## proposal Round 2 — 2026-12-12 00:25
### 🔴 Fixed
 - `runtime-log-introspection` is now listed as a modified capability: introspection marking, no query text, new columns returned as top-level fields, read-time masking from the boot snapshot.
 - The `vault-runtime-lookup` rule "confirmation before consulting the vault" and its scenario are explicitly named as changed.
 - The `secure-secret-resolution` "arbitrary string values / not inspected" requirement is named as replaced. A non-string value stopping startup is now listed under BREAKING.
 - `structured-event-logging`: the "closed at ten" rule is amended to thirteen and marked BREAKING. The narrowing of masking sources (every vault value → `[secrets]`, plus the 6-char minimum) is called out.
 - The MCP `env`/`headers` masking commitment and the test that forces credential-like config fields to be declared are now in the proposal.
 - `sqlite-log-store`: the stored-row requirement (`exit` → `exit_code` column) and the indexed-lookup requirement are named as changed.
### 🔴 Outstanding
 - **The brief contradicts itself and the proposal**:
   - `outcome` is a new column (brief :79, proposal) but is still listed under "Stays in `extra`" (:81).
   - The "Fields never masked" list (:67) leaves out the new `server` and `outcome` columns, so it is unclear whether they are masked.
   - The third-party logger list at :70 (`mcp.*`, `openai`, `anthropic`, `google*`) conflicts with :105 (adds only `httpcore` and `mcp.client.*`). The proposal follows :105; make :70 match it.
   - :58 says `_current_vault_secrets` both "keeps re-reading" and "switches to the snapshot". Keep only the second.
### 🟡 Suggestions
 - **Read-time masking sources**: the proposal says read-time masking uses "`[secrets]` only". Say whether it also includes declared config credentials, MCP `env`/`headers` values and runtime OAuth tokens (as the write-time gate does), or deliberately excludes them.
 - **`BOOT_END` counts**: state that the warning/error counts are the same set the digest collects, so the two agree.
 - **Other specs not yet checked**: `provider-credential-inheritance`, `shell-env-management` and `builtin-tool-execution` are still not checked for vault or dispatcher wording. They are low risk; confirm in specs.
 - **Code claim checked**: the root logger is at INFO (`agent_logging.py:363`) and `httpx`/`telegram` are already set to WARNING (:368-370). The proposal's claims that DEBUG step markers are "not stored by default" and that third-party loggers are "existing WARNING-only" are accurate.

## proposal Round 3 — 2026-12-12 00:26
### 🔴 Fixed
 - The brief no longer contradicts itself:
   - `outcome` is no longer listed under "Stays in `extra`" (:81).
   - `server` and `outcome` are in the never-masked list (:67).
   - The third-party logger row (:70) matches :105 and the proposal.
   - `_current_vault_secrets` now only "returns the boot-time masking set" (:58-59).
### 🔴 Outstanding
 - None. `proposal.md` matches the brief and names every existing spec it contradicts.
### 🟡 Suggestions
 - **Minimum length for shell and read-time masking**: does the 6-character minimum also apply to shell-output and read-time masking? Today read-time masking has no minimum (AGENTS.md). If the shared set applies the minimum everywhere, that narrows `log_query`/`log_detail`/shell masking and should be stated in the `runtime-log-introspection` capability line; if it does not, say so.
 - **Noise bullet**: it says "prose duplicates of run start/end are removed" without the brief's exceptions. `Running scheduled job …` is kept and gains `job`/`job_run_id`; `spawn_agent … failed/cancelled` is kept with `error_type`/`err`. Add one clause so the specs don't remove them.
 - **`job_run_id`**: this new field appears only in the brief; mention it with the other RUN/job fields, or leave it to design explicitly.

## design Round 1 — 2026-12-12 00:30
### 🔴 Fixed
### 🔴 Outstanding
 - **D8 structured fields from stdlib loggers are lost.** `log_failure(logger, msg, failure, **fields)` is described as "plain `logger.warning(msg, extra-fields)`". The foreign chain (`agent_logging.py:183-190`, `foreign_pre_chain=shared`) has no `structlog.stdlib.ExtraAdder`. Stdlib `extra=` keys therefore never reach the event dict, so `error_type`/`http_status`/`provider` would be missing from the store. Today's only `extra=` use reads `_record` directly (:207). Decide one of: (a) emit through a structlog bound logger or `log_event`, or (b) add `ExtraAdder` to the shared chain. Option (b) must place it before `redact_free_text`.
 - **D3 `cap_free_text` contradicts the frozen proposal and ADR-0032.** The proposal says failure records carry "the full non-empty error text". ADR-0032 / `log_detail` promise full fidelity up to 65536 chars, with dump artifacts above that. An 8,000-char write-time cap on `err` discards stack traces before `log_detail` can see them. Either exempt `err` (or raise the cap to ≥ 65536), or list it under Open Questions as an ADR-0032 conflict.
 - **D5 `finish_reason` has no source.** `ChatResponse` (`interfaces.py:63-72`) has only `text`/`tool_calls`, and the text path returns `str`. "From `ChatResponse` when present" will never be present. The design must say how adapters pass `finish_reason` (and usage) to `_logged_chat_invocation`, e.g. through the same per-invocation accumulator as `track_usage` (`llm_client.py:518`).
 - **D12 unknown key → "not found" without confirmation is a new behaviour outside the frozen proposal.** It contradicts the `vault-runtime-lookup` scenario "Missing key in vault after user approval". The proposal changes only the `[values]` and `[secrets]` paths. It also lets the LLM test which keys exist without asking the operator. Drop it, or raise it as an Open Question.
 - **D11 collection window contradicts the brief.** The brief ends the window at Telegram `_post_init`; the design closes the collector at BOOT_END, before `T.run()`. As a result, warnings raised in `_post_init` (e.g. "Could not register bot commands", `telegram_interface.py:1003`) are neither digested nor counted. Align with the brief or record the change explicitly, and keep BOOT_END counts equal to the digest set.
### 🟡 Suggestions
 - **Confirm/cancel path (`builtin_executor.confirm/cancel`, ~545-705):** D5 stores only `call_id` with the pending token. Also store `step` (and the trace/agent if `confirm` can run on another thread), and re-bind `call_id` while the confirmed operation executes, so records emitted inside it carry it (D4 binds only inside `execute()`).
 - **Plan-step attribution:** `parent_call_id` is "the call current at submission". When the executor launches plan steps outside a tool call (`execution_plan.py` pools at ~977-993), this is NULL. Add a plan/step identifier (e.g. `plan_step` in `extra`, set on RUN_BEGIN) so "which plan step produced this" can be answered.
 - **BOOT_END counts:** count every WARNING+/ERROR record, not just the 200 stored records.
 - **Rollback (Migration Plan 3):** the claim "previous release … works with the migrated store" is only partly true. The old `log_query` filters `tool` via `json_extract(extra,'$.tool')` and the old `row_to_record` iterates the 8 old `WIDE_COLUMNS`. New rows therefore lose `tool`/`dur_ms`/`model`/`exit_code` and do not match tool filters after a rollback. State this.
 - **`introspection` stored as `1`/NULL** (D7) differs from the brief's `INTEGER (0/1)`. Pick one so SQL (`= 0` vs `IS NULL`) is predictable.
 - **D6 / D8 discovery logging:** `ModelDiscoveryError` is documented as not retaining the HTTP exception or URL (`model_discovery.py:29-35`). Confirm `provider-model-catalog` has no requirement against logging the cause message. Note that masking covers only registered credential values, not URL query/path secrets that are not in the vault.
 - **Mermaid:** `\n` inside quoted flowchart labels renders literally in many viewers; use `<br/>`. The diagrams are otherwise consistent with D1-D11.
 - **SQL value:** the columns answer why X failed (`error_type`/`err`/`http_status`), run timeline (`trace`+`step`+`call_id`), failures by tool/server/provider, last startup (BOOT_* by `boot_id`), sub-agent attribution (RUN_BEGIN.`parent_call_id` → TOOL_START.`call_id`) and LLM latency/tokens per model (LLM_END). No blocking gap beyond the plan-step note and `finish_reason` above.
 - **Code claims verified:**
   - Processor order (`agent_logging.py:183-190`).
   - 8 `WIDE_COLUMNS` and an explicit-column INSERT (`sqlite_log.py:84-122`).
   - Tool filter `json_extract` (`logquery_helpers.py:180`).
   - `_safe_code` collapse (`model_registry.py:702-705`), and the discovery codes listed in D8 all exist in `model_discovery.py`.
   - `_post_init` flush (`telegram_interface.py:1004-1007`).
   - Worker threads in `sub_agent_supervisor`/`execution_plan` (contextvars not inherited, as stated).
 - **ADRs:** conflicts with 0003, 0004, 0023 and 0025 are correctly under Open Questions; 0028 is unaffected; add 0032 (see the `cap_free_text` item).

## design Round 2 — 2026-12-12 00:32
### 🔴 Fixed
 - D3/D8: `ExtraAdder` is in the shared chain before `redact_free_text` (:116-119), and `log_failure` emits through a structlog bound logger (:187). Structured fields now reach the store.
 - D3 cap: `err` is capped at 65,536 chars, which equals the ADR-0032 `log_detail` bound (:121). This keeps the proposal's "full error text"; the ADR-0032 note is in Open Questions (:275).
 - D5 `finish_reason`/usage: the per-invocation `CallStats` contextvar is fed by the existing `track_usage` (`llm_client.py:518`) plus a new `track_finish` (:156). Absent values are omitted.
 - D12: unknown keys keep confirmation first; only `[values]` membership is checked before confirmation (:250). Consistent with the frozen proposal and the remaining `vault-runtime-lookup` scenarios.
 - D11 window: an idempotent `finish_startup()` runs at the end of `_post_init` (or in `main.py` without Telegram). `_post_init` warnings are captured, and BOOT_END counts equal the unbounded collector counters (:241-242), consistent with the brief.
### 🔴 Outstanding
 - None.
### 🟡 Suggestions
 - **Stale risk line**: Risks :261 still says "8,000-char cap per free-text field" (`err` is now 65,536); :262 says the collector is "detached at BOOT_END", which is right but should name `finish_startup()`. Align both with D3/D11.
 - **Plan as a tool call** (:161, `react_loop._run_plan` at :2011 exists): state whether `tool = "plan"` TOOL_* records count towards RUN_END `tool_calls`/`tool_failures`. Also say whether a plan whose steps partly failed ends as TOOL_END or TOOL_FAILED, so "failures by tool" is not ambiguous.
 - **`ExtraAdder()` with no allow-list** copies every non-standard `LogRecord` attribute, including the existing `scheduled_selector_warning` marker, into `extra`. This is harmless, but consider an allow-list or dropping internal markers so they don't become stored fields.
 - **D6 reason phrase**: note that it comes from the HTTP status line (e.g. `httpx.Response.reason_phrase`), never the body, so it cannot carry a URL.
 - **Code claim verified**: `react_loop._run_plan` exists (:2011); the `plan` action dispatch is at :1582.

## specs Round 1 — 2026-12-12 00:39
### 🔴 Fixed
### 🔴 Outstanding
 - **`log-error-cause-capture/spec.md:11-13` and `:48-50` contradict `provider-model-catalog/spec.md` (scenario "Authentication failure is reported specifically") and the code.** In `model_discovery.py:86-88`, `authentication_required` is a *pre-request* check (Ollama key missing) and never has an HTTP status. An HTTP 401 surfaces as `provider_request_failed` with `http_status = 401`, which is what provider-model-catalog says. Fix: in both log-error-cause scenarios use `error_type = "provider_request_failed"` + `http_status = 401`. Alternatively, make the first scenario a pre-request `authentication_required` with no `http_status`.
 - **`structured-event-logging/spec.md:156`** — "Every record emitted during a ReAct step MUST carry that step's `step`" exceeds frozen D4. D4 binds `step` as a contextvar on the loop thread only and explicitly accepts that records from other threads (MCP loop thread, writer, pool threads) lack call context. As written, the requirement is untestable or false for MCP-thread records. Fix: "Every record emitted on the run's thread during a ReAct step …", matching the `call_id` sentence.
 - **`startup-warning-digest/spec.md:27` + scenario "One recipient fails"** — per-user delivery-failure handling (WARNING per failure, continue with the others) is not in frozen D11. D11 only says "sends it to `allowed_ids` and logs one INFO with the recipient count". Either add it to the design (amendment) or drop the sentence and scenario. Also say whether a per-user failure WARNING emitted *after* `finish_startup()` is excluded from counts (it is, by the window rule — state it in the scenario).
### 🟡 Suggestions
 - **LLM correlation has no scenario** (`structured-event-logging/spec.md:156` covers LLM requests in text only). Add: "LLM_CALL and LLM_END of one request share `call_id` and carry `step`", with concrete values.
 - **`structured-event-logging/spec.md:194`** — name the field: "carrying `agent_name`" (D5). Add a BOOT_BEGIN scenario asserting `agent_name`, and a scenario for BOOT_END at WARNING when `errors = 1`.
 - **`structured-event-logging/spec.md:86`** — the RUN_BEGIN scenario omits `job` (D5). Add "`job` for scheduled runs" so "runs of job X" is an equality predicate on RUN_BEGIN.
 - **`structured-event-logging/spec.md:105`** — "One masking set serves every masking consumer" reads as a contradiction of the 6-char minimum versus `runtime-log-introspection` "no minimum length". Reword: "one masking set; log records use only values ≥ 6 chars, shell output and read-time masking use every value (D2 `log_needles`/`all_needles`)". Also add a shell-output scenario (`PIN = "1234"` masked in a shell artifact). No spec currently states shell-output masking behaviour.
 - **Missing scenarios for D2/D9 requirements stated in text only**:
   - every MCP `env`/`headers` value is masked (e.g. `headers.Authorization = "Bearer abcdef123"`);
   - the OAuth "tokens written to disk" record is DEBUG and has no `scope`;
   - `reason = "rejected_action"` (`log-error-cause-capture/spec.md:80`; only unparseable/empty have scenarios).
 - **Unresolved from design round 2: plan and RUN_END counts.** State whether `tool = "plan"` counts in RUN_END `tool_calls`/`tool_failures`, and when a plan call ends TOOL_END versus TOOL_FAILED. Otherwise "failures by tool" for `plan` is ambiguous.
 - **`runtime-log-introspection/spec.md:40`** — "an explicit wide scope" is not concrete. Use, e.g., "with `tool = \"shell\"` and no trace/prompt filter (full retention)".
 - **`runtime-log-introspection/spec.md:58`** — "does not contain `1234` in place of the secret" is ambiguous. Use "the returned record contains `pin=` followed by the masking placeholder and does not contain `1234`".
 - **Never-masked list (`structured-event-logging/spec.md:~101`)** — add the generated identifiers `plan_step`, `label` and `finish_reason`. They are equality keys for analysis and are produced by our code; today they would be masked like free text.
 - **Analysis:**
   - Startup degradation (`boot_id` + BOOT_END + `error_type`/`http_status`), run failures (`trace`/`call_id`/`error_type`/`err`), start/end pairing (`call_id`), parent/child (`parent_call_id`) and excluding introspection (`introspection = 0`, NOT NULL default 0) are all answerable by equality on columns.
   - The only non-column key is `plan_step` (in `extra`, frozen D5/D7), which needs `json_extract`. Acceptable, but say so in the sqlite-log-store `extra` list (`spec.md` :5 lists `args, err, goal, finish_reason, pid`; add `plan_step`, `job`, `job_run_id`, `label`).
### 🟢 Notes
 - No scenario was dropped from any MODIFIED requirement. `secure-secret-resolution` "Vault supports arbitrary string values" is properly REMOVED with Reason/Migration, and its two scenarios are re-homed as "Values section holds a base URL" / "Secrets section holds a bearer header".
 - D1 vault messages, D7 columns/indexes/migration (`introspection` reads 0 on old rows), `exit` → `exit_code`, the tool filter OR predicate, D3 caps (65,536/8,000 with marker, scenario arithmetic correct), D10 fingerprint/`rows`/no audit, D11 window and counters, and D12 (confirmation-first for non-`[values]` keys) are covered and consistent with the frozen design.
 - The never-masked list matches the store's column set, plus `pid`, `job` and `job_run_id`.

## specs Round 2 — 2026-12-12 00:41
### 🔴 Fixed
 - **Round-1 🔴1:** `log-error-cause-capture` :11-13 and :53-55 now use `provider_request_failed` + 401, matching `provider-model-catalog` and `model_discovery.py`. The new pre-request `authentication_required` scenario (:16-18, no `http_status`) matches `model_discovery.py:86-88`.
 - **Round-1 🔴2:** `structured-event-logging` :166 now scopes `step`/`call_id` to the run's thread and says that records on threads without a bound call MAY lack them, consistent with D4.
 - **Round-1 🔴3:** withdrawn, the round-1 finding was a reviewer error. Frozen D11 (`design.md:244`) already specifies per-recipient failure WARNINGs and delivery to each `allowed_ids` entry. The spec (`startup-warning-digest` :27, :64) now also states those WARNINGs are not counted.
### 🔴 Outstanding
 - None.
### 🟡 Suggestions
 - **`structured-event-logging` :229** — "the first stored record of the new `boot_id` is `BOOT_BEGIN`" may be untestable. Store open/retention at startup (`sqlite_log` startup retention) or `setup_logging` itself can log before `main.py` emits BOOT_BEGIN. Either guarantee BOOT_BEGIN is the first record (emit it inside `setup_logging` before retention runs), or weaken the scenario to "a `BOOT_BEGIN` record with `agent_name = \"pie\"` is stored for the new `boot_id`".
### 🟢 Notes
 - **Applied and checked:**
   - LLM `call_id` scenario (:179);
   - BOOT_BEGIN `agent_name` and BOOT_END at WARNING (:216-234);
   - masking rule: log records ≥6 chars, shell and read-time masking every value (:105), with shell scenario :147 and MCP header scenario :153;
   - OAuth DEBUG scenario (:301);
   - `rejected_action` scenario (`log-error-cause-capture` :103);
   - plan counting scenario (:198-202), consistent with D5 `design.md:161`;
   - introspection wording (`runtime-log-introspection` :40, :55-59);
   - `sqlite-log-store` `extra` list (:5).
 - **Deferred (accepted):** `plan_step`/`label`/`finish_reason` stay off the never-masked list because frozen D3 fixes it. The risk is limited to a secret value colliding with a generated value.
 - **Cross-capability consistency holds:** never-masked list vs columns, `exit` → `exit_code`, tool-filter OR predicate, 6-char minimum (logs) vs no minimum (shell, read-time).
 - **Analysis questions:** all listed questions are answerable with equality on columns; only `plan_step` needs `json_extract`.

## adr Round 1 — 2026-12-12 00:43
### 🔴 Fixed
### 🔴 Outstanding
 - **ADR-0056 Context and Supersedes misattribute content to ADR-0004.** ADR-0004 names redaction only as one step of the shared processor chain (`adr/0004…:25,37`). It says nothing about where the values come from (vault), read-time masking, or "every field". The "vault values only" source comes from the implementation (`main._read_vault_secrets`). The every-field scope also comes from the implementation (`agent_logging._make_redactor`, :97-101). Read-time re-reading comes from `secrets_log._current_vault_secrets` and the `structured-event-logging` spec. Fix:
   - (a) Describe these as current implementation and spec behaviour, not as ADR-0004's decision.
   - (b) Restate the relation as "amends/refines ADR-0004's redaction step (the processor stays; its source and scope are now decided here)". Alternatively, keep "partial" but quote only what 0004 actually decided.
 - **ADR-0056 omits ADR-0028.** ADR-0028 (`:29`) decided that shell output artifacts keep "vault-secret redaction". 0056 changes that source to the masking set: `[secrets]`, declared credentials, MCP `env`/`headers` and runtime tokens, and it no longer covers `[values]`. This is a real partial change to an in-force ADR. Name ADR-0028 (partial, shell-artifact redaction source) in 0056's Supersedes and in `adr.md`.
 - **ADR-0055 is marked as fully superseding ADR-0003, but it is partial.** Status says "supersedes ADR-0003" (full), while its own Supersedes section keeps "TOML as the vault format" in force. Fix the status to "supersedes ADR-0003 (partial — flat layout only)" and update `adr.md` to match.
### 🟡 Suggestions
 - **ADR-0057 bundles several decisions:**
   - taxonomy and correlation identifiers (its title);
   - error-cause rules (no silent code collapse);
   - noise policy (STEP at DEBUG, prose removal, which simply continues ADR-0023);
   - introspection marking.

   Keep 0057 to the taxonomy and correlation decision. Error-cause capture is a durable cross-module contract; give it its own ADR or leave it to the `log-error-cause-capture` spec. Leave noise and introspection to the specs. Also move the "`exit` → `exit_code`" consequence to ADR-0058, which is where the column rename belongs.
 - **ADR-0056 Context, overstated claims:**
   - "Several emitters truncate values before redaction": design D3 identifies one (`tool_formatting._compact_args_repr`). Say "an emitter".
   - "A short secret can corrupt the equality keys": write-time masking already has a 6-char minimum. The real risk is (i) values of 6 or more characters matching inside generated identifiers and (ii) read-time masking with no minimum. Reword.
 - **ADR-0055 Context** says the operator "may keep the vault encrypted or otherwise unavailable after startup". Vault encryption is a design Non-Goal (only "future single decryption point"). Phrase it as an enabling future option, not current operator practice.
 - **ADR-0058 Context** lists `tool` among "fields introduced by ADR-0057". `tool` already existed in `extra`; say "fields introduced or promoted".
 - **Status convention:**
   - Recent precedent is mixed: ADR-0054 uses "Proposed", while ADR-0034 and ADR-0053 (also produced by openspec changes) use "accepted, supersedes … (partial …)".
   - Keeping "Proposed" until implementation is defensible.
   - Add an explicit archive or implementation task that flips all four to "accepted, supersedes …". Otherwise the openspec instruction is never met and the superseded ADRs stay nominally in force.
### 🟢 Notes
 - Prior ADR files are untouched: `git status` shows only the four new untracked files in `adr/`.
 - Every ADR has a Supersedes section that names what stays in force. ADR-0057 and ADR-0058 have accurate partial scopes against ADR-0023 (ten-member taxonomy, field sets) and ADR-0025 (eight wide columns and their indexes).
 - Decisions match the frozen design: D1/D12 → 0055; D2/D3 → 0056; D4-D6/D10 → 0057; D7 → 0058. Nothing exceeds the design.
 - Considered options and negative consequences are honest: restart, rollback, short secrets, uncorrelated thread records, old-row/`extra` split.
 - ADR-0057 Context claims are factual (no LLM end event, no process identity, collapsed discovery codes). ADR-0032 and ADR-0034 are correctly recorded as respected.

## adr Round 2 — 2026-12-12 00:44
### 🔴 Fixed
 - **ADR-0056 / ADR-0004 attribution:** Context now attributes the current behaviour to code and spec (`main._read_vault_secrets`, `agent_logging._make_redactor`, `secrets_log._current_vault_secrets`). The relation to ADR-0004 is "refines its redaction step", stated explicitly as not a supersession, in both 0056 and `adr.md:13,24`.
 - **ADR-0056 / ADR-0028:** 0056 now partially supersedes ADR-0028, limited to the source of shell-artifact redaction. The `[values]` exclusion is stated, and `adr.md:14` is updated.
 - **ADR-0055 / ADR-0003:** the status is now partial (flat vault layout only), matching its Supersedes section.
### 🔴 Outstanding
 - None.
### 🟡 Suggestions
 - **ADR-0055 Context, line 19,** lists `secret_get` and read-time masking as re-readers. It omits provider credential resolution, which design Context says re-reads the vault on every `/models` refresh, plus the graph-memory and embedding credential paths. Optionally say "read in six places, including on each `secret_get`, each provider refresh and by read-time masking", so the stability argument is complete.
### 🟢 Notes
 - **Status lines:** all four now read "Accepted, supersedes ADR-XXXX (partial — …)", consistent with the openspec instruction and the ADR-0034/0053 precedent. No archive-time flip is needed.
 - **Scope:**
   - ADR-0057 is narrowed to the taxonomy, correlation identifiers and `error_type` as a field. Error-cause rules, noise and introspection are explicitly left to specs (:27).
   - `exit` → `exit_code` now lives in ADR-0058 (:27, :34).
   - ADR-0058 says "introduced or promoted" (:17).
 - **Context claims** in 0056 are now accurate: a single truncating emitter, and the identifier-corruption risk scoped to ≥6-char matches plus read-time masking with no minimum.
 - **Prior ADR files** are still untouched; `git status` shows only the four new files in `adr/`. All four ADRs remain consistent with frozen D1-D12 and the specs.

## tasks Round 1 — 2026-12-12 00:46
### 🔴 Fixed
### 🔴 Outstanding
 - **Dependency order: `classify_failure` comes after its consumers.** Task 7.1 implements `classify_failure`/`log_failure`, but 6.2 (LLM_FAILED) and 6.5 (TOOL_FAILED `error_type`/`http_status`) already need it. Move 7.1 before 6.x, e.g. as 6.0 or at the end of group 2.
 - **Missing coverage, `log-error-cause-capture` "HTTP library exception"** (LLM_FAILED with `error_type` = class name and `http_status = 429`), plus the `structured-event-logging` "LLM failure is recorded exactly once" fields `provider`/`error_type`. Task 6.2 tests only `model`/`provider`/`dur_ms`. Add to 6.2: LLM_FAILED carries `error_type` and `http_status` from `classify_failure` (fake 429 exception with `response.status_code`).
 - **Missing coverage, `secure-secret-resolution` "Top-level keys mixed with sections stop startup".** Task 1.1 lists unsupported table, duplicate key and non-string value, but not the mixed layout. Add it, asserting the D1 message that names key `X`.
 - **Missing coverage, `provider-model-catalog` "Authentication failure is reported specifically", clause "`/models` shows the `openai` provider as stale with code `provider_request_failed`".** Task 7.3 covers only refresh reports and the startup warning. Add a `/models` presentation test (existing `tests/test_catalog_enriched_presentation.py` or the `/models` command tests) and add that file to 11.1.
 - **11.1 allowlist misses existing tests that will be affected by the change:**
   - `tests/test_scheduled_model_admission.py` and `tests/root_startup_harness.py` users reference `parse_vault_content`/`_read_vault_secrets`, which task 1.2 removes or replaces.
   - The `secret_get` regression suites (`test_builtin_dispatch_routing.py`, `test_grant_ledger_veto.py`, `test_grant_ledger.py`, `test_subagent_confirm_grants.py`, `test_native_tool_contract.py`, `test_execution_disposition.py`) are affected by 3.1's confirmation change.
   - `tests/test_docs_examples_11_1.py` validates README/config examples that 10.1 edits.

   Add them explicitly, or the "zero new skips / green" claim is unverified.
### 🟡 Suggestions
 - **Scenarios covered only indirectly; add explicit assertions:**
   - "A declared config credential is masked" (`sk-live-123456` via `env:`): 2.2 feeds the registry but no task asserts the stored `err` is masked. Add it to 2.4.
   - "A runtime-registered token is masked at read time" (`runtime-log-introspection`): 2.6 tests only `PIN`. Add a token registered after startup and read with `log_detail`.
   - "Failed MCP tool record explains itself" (`server`, URL in `args`, timeout `err`): 6.5 tests only `tests/test_builtin_executor.py`, but the MCP path is `react_loop._tool_span`. Add an execution-harness MCP test.
   - "Lookup uses the startup snapshot" (`vault-runtime-lookup`, file changed after start): 3.1 doesn't change the file. Add it.
   - "Last startup is selectable" / "Process-scoped query returns one startup" / the index-seek scenarios: 4.1 checks that indexes exist. Use `EXPLAIN QUERY PLAN` for the `boot_id`/`call_id` seeks and a two-boot fixture.
   - "Missing run context degrades gracefully" (startup record with `boot_id`/`pid` and no trace): add it explicitly to 2.3.
 - **Task size:** 7.6-7.9 (sweeps) and 6.3 (four adapters) are unlikely to fit in 2h and have no concrete test ("add tests for each changed site"). Split them per module or adapter, and require each sweep task to list the changed `except` sites and one test per site.
 - **1.2 removes `main._read_vault_secrets` before the registry (2.1) exists.** Either keep a temporary snapshot-fed masking source in 1.2 or merge the masking switch into 2.1/2.4, so the tree stays green between tasks.
 - **1.2 should mention D1's retained `parse_config(vault_file=…)` adapter** for existing tests and CLIs, with a test that it builds a snapshot.
 - **11.1** should also say "`make lint` equivalent incl. `--exclude interfaces.py`" to match AGENTS.md Dev Commands, and state the baseline count source.
### 🟢 Notes
 - **Mostly covered:** every other scenario in the nine delta specs maps to a task with a concrete test. That includes the vault messages, the 6-char minimum, the caps and marker arithmetic, correlation pairing, confirm/cancel rebind, plan counting, BOOT events, the digest grouping/limits/no-recipients/disabled/per-recipient failure, introspection `fp`/`rows`/no audit line, `exit` → `exit_code`, and the tool-filter OR predicate.
 - **Order and scope:** the rest of the order is sound — registry (2.1) before redactor (2.4); schema (4.x) before column-landing assertions (7.1+); correlation (5) before lifecycle content (6). Tasks stay within D1-D12 and ADR-0055..0058; no added scope found.
 - **Docs task 10.1** covers README (vault sections, restart, migration/rollback, digest, fields), `config.toml.example` and AGENTS.md, as the design Migration Plan requires.
 - **Validation:** the 11.1 allowlist is explicit and every listed file exists. It excludes `tests/nsjail/` and states zero new skips, per AGENTS.md.

## tasks Round 2 — 2026-12-12 00:48
### 🔴 Fixed
 - **Round-1 🔴1:** `classify_failure`/`log_failure` are now task 2.1, ahead of masking (3), lifecycle (7) and first fixes (8).
 - **Round-1 🔴2:** 7.2 covers "HTTP library exception" (fake 429 → LLM_FAILED `error_type` = class name, `http_status = 429`).
 - **Round-1 🔴3:** 1.1 covers "Top-level keys mixed with sections stop startup", plus the empty-file and nested-table cases.
 - **Round-1 🔴4:** 8.2 covers the `/models` clause of "Authentication failure is reported specifically" in `tests/test_catalog_enriched_presentation.py`.
 - **Round-1 🔴5:** the 13.1 allowlist has been extended. All 52 listed paths exist, except the five new test files the tasks create and the excluded `tests/nsjail/`. Vulture matches `make lint`, and the skip baseline source is named.
### 🔴 Outstanding
 - None.
### 🟡 Suggestions
 - **`tasks.md:4` (1.2)** says "until task 2.4, feed `snapshot.secret_values()` to the existing redactor". After renumbering, the redactor switch is task 3.4. Fix the cross-reference.
 - **`tasks.md:57-59` sweep rule** asks each task to list its `except` sites "in the task's commit message". AGENTS.md forbids commits without explicit user approval, so per-task commits may not exist. Record the site list in the task line or a `sweep-notes.md` under the change instead.
### 🟢 Notes
 - **Task count:** 48 checkbox tasks, not 49.
 - **Round-1 🟡 items checked:**
   - declared credential masked (3.4);
   - runtime token masked at read time (3.6);
   - MCP TOOL_FAILED through the harness (7.7);
   - snapshot after a file change (4.1);
   - `EXPLAIN QUERY PLAN` plus a two-boot fixture (5.1/5.2);
   - missing run context (3.3);
   - adapters split (7.3/7.4);
   - nine per-module sweep tasks with a one-test-per-site rule;
   - interim green path (1.2);
   - `vault_file=` adapter (1.2).
 - **Order:** dependencies are sound: snapshot → classification → registry/redactor → `secret_get` → schema → correlation → lifecycle → first fixes → sweep → noise/introspection → digest → docs → verification.
 - **Coverage and scope:** every scenario in the nine delta specs now maps to a task with a concrete test, and no scope beyond D1-D12 / ADR-0055..0058 was found.

## Apply-time amendment — 2026-12-16 (pending review)
 - **startup-warning-digest:** the scenario "Telegram disabled" was replaced by "Startup ends before Telegram post-initialisation", and the requirement's completion rule was reworded to match. Rationale: there is no Telegram-disabled mode (`[telegram] bot_token` is required and `main._run` always runs `TelegramInterface`), so the scenario could not be implemented or tested. The only case where post-init never ends startup is an early stop or failure. Approved by the user before implementation; design D11, task 11.3 and the proposal were updated to match. This amendment has not had a spec review round.

## Apply-time amendment — 2026-12-16 13.2 strict-warning repair (pending review)
Purpose: clear the 17 `openspec validate --strict` warnings (requirement text over 500 characters) without changing meaning. Sentences were moved verbatim into new ADDED requirements unless marked *reworded*. Every base scenario stays in its MODIFIED block. Only scenarios that are new in this change were moved; a scenario marked *dup* is a copy of a base scenario that still stays in place.

**Split map (original requirement → new requirement: content moved)**
- **log-error-cause-capture**
  - → "Failure cause fields are derived in a fixed order": sentences 2–3 and 5 scenarios.
- **provider-model-catalog**
  - → "Discovery failure codes are enumerated": the code list, *reworded* as "The specific discovery failure code MUST be one of …", plus the Timeout scenario.
  - → "Discovery failure warnings carry HTTP facts without payloads": the http_status and no-payload sentences, plus the Auth scenario.
- **runtime-log-introspection**
  - → "Introspection records never contain search terms": *reworded* subject from "Their lifecycle records" to "The lifecycle records of `log_query` and `log_detail`".
- **startup-warning-digest**
  - → "Startup collection has a fixed window".
  - → "Startup digest text is grouped and bounded".
  - → "Startup digest delivery failures are isolated".
- **secure-secret-resolution**
  - → "Vault is read once into an immutable snapshot": Rule sentence 2.
  - → "Legacy flat vault is accepted as secrets".
  - → "Invalid vault layouts stop startup": *reworded* as "Any layout other than `[secrets]`/`[values]` tables of string values or the legacy flat format MUST stop startup…".
- **vault-config-resolution**
  - → "Later credential resolution uses the startup snapshot": *reworded* as "…MUST use the startup vault snapshot used for `sec:` resolution…".
- **vault-runtime-lookup**
  - → "Plain values are returned without confirmation": *reworded* opening "For `secret_get`, a key held in `[values]` …", plus the full Rule line.
  - → "Retrieved vault values are never logged": *reworded* subject "The value returned by `secret_get` MUST NOT …".
- **sqlite-log-store**, "SQLite WAL store as the structured log sink": the single column sentence was split into two.
  - → "Records map to wide columns": the column list, the `exit`→`exit_code` sentence, and scenarios "Tool failure fields land in columns" and "Legacy exit key is stored as exit_code".
  - → "Remaining fields are kept in extra and search_text": *reworded* as "All remaining operational fields (…) MUST be stored in an `extra` JSON column, and each row MUST carry a `search_text` column …". Also takes Rule sentence 1 and *dup* "A structured record is stored as a row".
  - → "Typed columns hold only typed values": the integer and introspection sentences, plus "Non-integer measure stays in extra".
- **structured-event-logging**, "Structured run identity on every record"
  - → "Every record carries process identity": the process sentence and its Rule sentence, plus both worker-thread and restart scenarios.
  - → "Prompt id is bound at run start": *reworded* the Rule statement into "MUST be bound … and MUST be inherited …", plus *dup* "Sub-agent logs inherit the parent prompt id".
- **structured-event-logging**, "Closed event taxonomy at hot call sites"
  - → "Each lifecycle moment is recorded once": sentence 2, the LLM_END sentence and the duplicate-prose Rule sentence, plus "LLM success is recorded exactly once".
  - → "Unexpected tool exceptions close their span once": *dup* of the unexpected-exception scenario.
  - → "Event vocabulary has thirteen members": *reworded* "stays closed" as "MUST stay closed", plus the ERROR-reserved and STEP DEBUG sentences and *dup* "Event vocabulary is closed and discoverable".
- **structured-event-logging**, "Secret redaction in logs"
  - → "Masking set covers every secret source", with its 4 scenarios.
  - The free-text/generated-field sentence was split and *reworded*:
    - → "Masking applies to free-text fields before truncation": "…any other string field that is not a generated field", plus the truncation sentence.
    - → "Generated log fields are never masked": "Masking MUST NOT alter the generated fields …", same list.
  - → "Short secrets are masked only outside log records": *reworded* the six-character sentence and the Rule's per-consumer sentence into one MUST sentence with the same thresholds.
  - → "Credential configuration fields are declared".
- **structured-event-logging**, ADDED "Calls, steps and child runs are correlated", retitled "Calls are correlated by call id"
  - → "Records carry their step number".
  - → "Child runs point at their launching call".
  - → "Deferred calls close with their original identity".
- **structured-event-logging**, "Startup is bracketed …"
  - → "Startup end level reflects errors".
  - The completion sentence now uses the approved 11.3 wording: "at the end of Telegram's post-initialisation, or on exit when startup stops or fails before it".
- **structured-event-logging**, "Tool and LLM records are self-contained"
  - → "Closing tool records carry duration and outcome".
- **structured-event-logging**, "Routine and duplicate records are not stored"
  - → "Noisy routine records are suppressed": the OAuth, compaction and logger-level sentences.

**Flagged, not changed**
- secure-secret-resolution scenario "Vault file is overridden by environment variable" has no implementation counterpart.
- startup-warning-digest delivery requirement still says "and Telegram is enabled". Kept verbatim; it is always true.

**REQ-01 (implementation)**
- `main._run` now registers `finish_startup` and the error-flush callback on the root `ExitStack` right after `setup_logging`. Invalid `[security]` config and early failures therefore store BOOT_END and flush the store.
- The flush now also drains on non-zero `SystemExit`, and still never drains on `GraphMemoryStopError`/`DrainUnconfirmedError`.

No spec review round yet.

## Apply-time amendment — 2026-12-17 `SPC_VAULT_FILE` retirement (pending review)
Approved by the user ("retire that SPC_VAULT_FILE setting"). Not yet reviewed.

**Audit evidence.** Exact search across tracked files, all of `*.py`/`*.md`/`*.toml`/`*.example`, for `SPC_VAULT`, `VAULT_FILE`, `vault_file`, `vault_path`, `file_vault`, plus `os.environ`/`getenv` in non-test code. The repository has no CodeGraph index.
- **Runtime.** No code reads `SPC_VAULT_FILE`.
  - `main.main()` loads the vault from `xdg_paths(agent_name).secrets_file` (`main.py:599`) and passes that path to `load_config`.
  - `_run` uses `paths.secrets_file` (`main.py:672`, `main.py:739`).
  - `backfill_graph_memory.py` uses `xdg.secrets_file`.
  - The only environment inputs to the path are `XDG_*_HOME` (`xdg.py:76-79`).
- **Not overrides.** `vault_file=`/`vault_path=` are internal parameters that callers fill with the XDG path.
- **Config.** `file_vault` appears only in the removed-`[paths]`-keys list (`config_schema.py:1313`). `config.toml.example:154,249` already state that the path is not configurable.
- **Already retired.** ADR-0019 decision 4 and the canonical spec `openspec/specs/agent-scoped-directories` ("Vault is always at the XDG state path", with an "is ignored" scenario) retired the variable in the xdg-directories change.
- **Stale active claims.**
  - The delta `specs/secure-secret-resolution/spec.md` scenario "Vault file is overridden by environment variable".
  - The same scenario in canonical `openspec/specs/secure-secret-resolution/spec.md`. The canonical file was not edited; archiving this change syncs it.
  - Archived changes (vault-secret-manager, file-access-zones, nsjail-directory-access, xdg-directories) are kept as historical evidence.

**Disposition (spec).**
- OpenSpec rejects a MODIFIED block that drops a base scenario. "File-backed vault storage" therefore moved to REMOVED, with Reason and Migration, and was replaced by ADDED "File-backed vault at the XDG state path".
- The new requirement keeps the body sentence 1, the Feature/Rule lines and the three remaining scenarios verbatim.
- Sentence 2 is *reworded*: "The default vault path is …" became "The vault path is always … ; no environment variable or config field overrides it."
- It adds the scenario "Retired vault path environment variable is ignored".
- `openspec validate improve-log-quality --type change --strict` → valid.

**Disposition (tests).**
- No code change was needed.
- New regression: `tests/test_main.py::TestVaultSnapshotStartup::test_retired_vault_env_override_is_ignored`. It sets `SPC_VAULT_FILE` to a decoy vault and asserts:
  - the decoy is never opened;
  - the XDG vault is opened once;
  - `HOST` comes from the XDG vault;
  - `load_config` receives the XDG path.
- A temporary mutant (`os.environ.get("SPC_VAULT_FILE") or …` at `main.py:599`) failed the new test on the decoy-open assertion. The mutant was reverted; `main.py` has no `SPC_VAULT` reference.

**Flagged, not changed (out of scope).**
- `README.md:892` still says "a relative `[paths] log_file` lands here; an absolute path overrides". This describes the sibling retired `log_file`/`SPC_LOG_DIR` override.
- `README.md:980` heading "File storage defaults (override in `[paths]`)".

## Review outcomes — 2026-12-17 (read-only reviewer, as reported by the coordinator)
- **11.3 / REQ-01 — verified fixed.** BOOT_END is stored and flushed from `setup_logging` onward. This includes the invalid `[security]` config and failures before root resources exist. Unsafe drain failures keep the store.
- **13.2 strict split — behaviour preserved.** The requirement splits and rewordings in the 2026-12-16 mapping change no normative meaning; base scenarios stay in their MODIFIED blocks.
- **`SPC_VAULT_FILE` retirement — confirmed correct, no defect.** The REMOVED/ADDED replacement of "File-backed vault storage" and the regression test match the audit.
- **CHANGE-01 — addressed:** the proposal now records the retirement under What Changes, under `secure-secret-resolution` in Modified Capabilities, and in Impact (operator-visible).
- **LIFECYCLE-01 — addressed:** task 1.4 traces the regression test `tests/test_main.py::TestVaultSnapshotStartup::test_retired_vault_env_override_is_ignored` to the new scenario. 13.x checkboxes are untouched.

## Apply-time amendment — 2026-12-17 REQ-01/REQ-02 handled-failure fields (pending review)
Approved by the user: keep the class-free fixed-`error_type` paths and record them as narrow spec exceptions. Not yet reviewed.

- **REQ-01.** `/models` refresh now logs one structured, class-only WARNING per stale provider through `model_registry.log_refresh_failures`, which `main._refresh_model_catalog` also uses (the private `main._log_catalog_refresh_failure` was removed). No duplicate: startup logs only first-start discovery; each `/models` refresh logs only its own report.
- **REQ-02.** `error_type` added at `telegram_commands.py` (`cmd_effort` both branches; unexpected refresh exception → fixed `catalog_refresh_failed`), `telegram_callbacks.py` (effort ack, effort select, model select both branches), `mcp_client.py` OAuth timeout (`oauth_timeout`, `server`, `timeout_s`), `scheduler.py` spawn exception (`_log_spawn_exception`, fixed `launch_failed`, `job`), `builtin_tools/shell.py` nsjail setup failure (result `error_type`, `mode`, `exit_code`, `stderr`, `artifact`). Telegram class-only helpers add `cause` when `error_type` is a code.
- **Spec.** `log-error-cause-capture`: new ADDED requirements "Class-free failure sites carry a fixed cause" (exempts exactly the two fixed-`error_type` sites from the derivation order and cause-class rule) and "Class-only records name the cause class"; existing requirement text unchanged. Design D8 records the exceptions.
- **Tests.** `tests/test_handled_failure_fields_req02.py` (13 tests); `tests/test_builtin_executor.py::TestNsjailSetupFailureDiagnostics` warning tests moved from `caplog` to structlog `capture_logs`.

**Review disposition — 2026-12-17 (reviewer, as reported by the coordinator).** Code, tests and design for REQ-01/REQ-02 confirmed. The remaining finding was spec-only and has been addressed in `specs/log-error-cause-capture/spec.md`: "Class-free failure sites carry a fixed cause" now states that it overrides "Failure cause fields are derived in a fixed order" and the withheld-message cause rule of "Handled failures that continue work are explained" for exactly the two approved sites (`launch_failed`, `catalog_refresh_failed`). Each of those two requirements gains a cross-reference scenario ("Class-free sites override the derivation order", "Class-free sites override the withheld-message cause rule"); scenarios were used because inline text exceeded the validator's 500-character requirement limit. The missing full stop after "the cause class" was fixed. No code changes. Strict validation: valid.

## Review outcomes and spec cleanup — 2026-12-17 REQ-03/05/06 (pending independent spec review)
**Runtime review (read-only reviewer, as reported by the coordinator): PASS** for REQ-03 (cancelled deferred TOOL_END carries `dur_ms` from deferral and `exit_code = -1`), REQ-05 (an unexpected ordinary LLM exception closes the span once with `err = "unexpected_error"` and is re-raised unchanged; racing cancellations and non-`Exception` interruptions are not recorded) and REQ-06 (`_post_init` awaits the startup notice flush up to 30 s without cancelling it before `finish_startup()`). Evidence: `tests/test_runtime_req03_05_06.py`; updated `tests/test_client_lifecycle.py` and `tests/test_startup_digest.py`.

**Spec cleanup (user-authorized, spec-only; no runtime or test edits).**
- `structured-event-logging`: TOOL_END requirement states the cancelled deferred call's `cancelled = true`, `exit_code = -1` and deferral-to-cancel `dur_ms`; new scenario "Cancelled call closes with its original id". New requirement "LLM failure records are fixed and racing cancellations are not failures" (completed request, fixed `err` category, re-raise unchanged, no `LLM_FAILED` for a racing non-cancellation failure or a non-`Exception` interruption) with scenarios for the unexpected adapter exception, a provider-raised cancellation (`err = "cancelled"`, verified against current code), and a 503 racing a cancel; "Each lifecycle moment is recorded once" gains the scenario "Interrupted LLM request gets no closing record". "Startup is bracketed by process lifecycle events" now references the single startup-completion definition instead of repeating it.
- Misplaced scenario: "Start and end of a tool call share an id" moved from "Records carry their step number" to "Calls are correlated by call id"; the step requirement gains "Records inside a step carry its number" and "Records on an unbound thread may lack the step".
- Dedup (ADDED copies only; baseline scenarios in MODIFIED blocks kept): ADDED "Prompt id is bound at run start", "Unexpected tool exceptions close their span once" and "Event vocabulary has thirteen members" now carry distinct focused scenarios ("Run start binds the prompt id", "Unexpected MCP tool exception closes its span once", "Enumeration holds exactly the thirteen members").
- `startup-warning-digest`: "Startup collection has a fixed window" is the single definition (bot commands registered and notice flush finished or 30 s passed, flush never cancelled, later records — including from a still-running flush — not counted; early-exit case unchanged) with scenarios "Startup notice delivery warning is counted" and "A stuck notice flush does not hold startup". Collection scope is records reaching the root logger (verified: `StartupCollector` is a root handler; the graph-memory component logger and `sqlite_log_writer` set `propagate = False`), with scenario "Isolated component records are not collected". Digest lines always carry `×count`, `×1` for a singleton (verified in `telegram_formatter.format_startup_digest`).
- Design D11 (diagram, window, collector scope, digest text), the D-table rows TOOL_END/LLM_FAILED and task 11.3 were aligned. Task checkboxes unchanged.
- Observation, not changed: a provider-raised `LLMCancelledError` is still recorded as ERROR `LLM_FAILED` with `err = "cancelled"`; the spec now states this actual behaviour.
- `openspec validate improve-log-quality --type change --strict` → valid.

## Spec review findings B1/B2 — 2026-12-17 (pending re-review)
Reviewer (read-only, as reported by the coordinator) confirmed runtime PASS and the existing cancellation behaviour; findings were spec-only.
- **B1 (LLM closure wording).** The single LLM requirement was split and retitled: "LLM failure records carry a fixed category" (completion = reply or an `Exception` from the provider call; fixed non-sensitive `err`, `cancelled` at ERROR for a client/provider cancellation error; unclassified `Exception` → `unexpected_error`, same object propagates; a `BaseException` that is not an `Exception` gets no closing record and propagates unchanged) and "LLM failures racing a cancellation are not recorded" (classified failure converted to the cancellation error; unclassified exception propagates as the same object; no `LLM_FAILED` in either case). Same-object re-raise is limited to those cases. Scenarios: unexpected adapter exception, client/provider cancellation by category, classified race converted, unexpected race unchanged. Cross-reference in "Interrupted LLM request gets no closing record" updated to the new title. Baseline scenario "LLM failure is recorded exactly once" now says "a fixed, non-sensitive `err` category" instead of "error". Design D-table LLM_FAILED row aligned.
- **B2 (startup window).** The definition now says bot-command registration was *attempted* (success or failure) and the notice flush has *ended, normally or with an error*, or 30 s passed; D11 window text aligned.
- **Test docstring only.** `tests/test_cancellation_logging_6_7_prereq.py` module docstring no longer claims a client-owned cancellation is never an `LLM_FAILED`; it scopes the rule to failures racing a cancellation and notes the recorded `err = "cancelled"` path. No assertions changed.
- **Coverage test (no runtime change).** `tests/test_startup_digest.py::test_startup_notice_flush_warning_is_counted` — a WARNING logged by the awaited flush is counted in the stored BOOT_END.
- Evidence: `openspec validate improve-log-quality --type change --strict` → valid; `pytest tests/test_startup_digest.py tests/test_cancellation_logging_6_7_prereq.py tests/test_runtime_req03_05_06.py` → 83 passed; ruff, vulture, `git diff --check` clean.
