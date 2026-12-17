## Context

The structured log (ADR-0004 backbone, ADR-0023 exactly-once lifecycle, ADR-0025 SQLite WAL store) records lifecycle moments but not enough to explain them. Evidence and decisions are collected in `explore-brief.md`; motivation and scope are in `proposal.md`. Relevant current state:

- **Emitters**: `agent_logging.log_event` is called from `react_loop` (run/step, MCP tool span `_tool_span`), `builtin_executor.execute/confirm/cancel` (built-in tool lifecycle), and `llm_client._logged_chat_invocation` (the single LLM chokepoint, `llm_client.py:414`). Plain `logger.*` records flow through the same structlog chain.
- **Identity**: `bind_run_context(trace, agent, prompt_id)` binds structlog contextvars at run start (`react_loop.py:1816`, `agent_controller.py:768`, `sub_agent_supervisor.py:689`). Nothing identifies the process; startup records carry no identity.
- **Store**: `sqlite_log.record_to_row` maps eight wide columns; everything else goes into `extra` JSON; `search_text` is the casefolded full record. `log_query` filters `tool` via `json_extract(extra,'$.tool')`.
- **Masking**: `_make_redactor` (`agent_logging.py:82`) masks every string field with needles built once from `main._read_vault_secrets` (all top-level vault strings, ≥6 chars). Shell artifacts (`shell.py:788`) and `log_query`/`log_detail` (`secrets_log.py:545`, no minimum, re-reads the vault) mask again.
- **Vault**: flat TOML (`config_schema.parse_vault_content`) read in six places: `main.py:269`, `config_schema.py:1378` (`sec:` expansion), `config_schema.py:1457` (provider credential resolution, called per refresh), `graph_memory.py:1515`, `embedding_client.py:262`, `secrets_log.py:140` (`secret_get`, after confirmation).
- **Telegram**: `send_message_to_users` drops messages before the application exists (`telegram_interface.py:1659`); scheduled notices already use a queue flushed from `_post_init` (`telegram_interface.py:1005`, `enqueue_scheduled_notice`).
- **Threads**: sub-agents, plan steps and the SQLite writer run on worker threads. Python contextvars are not inherited by new threads, so process-wide fields cannot rely on contextvars.

In-force ADRs constraining this design: ADR-0003 (flat TOML vault), ADR-0004 (structlog backbone, contextvars identity, closed `LogEvent`, redaction layer), ADR-0023 (exactly-once lifecycle, closed at ten members), ADR-0025 (store schema), ADR-0028 (dot-home), ADR-0032 (list-detail log tools). ADR-0002 is superseded by ADR-0003.

### Current and target pipeline (C4-style component view of the agent process)

```mermaid
flowchart LR
  subgraph Process["Agent process (main.py)"]
    VS["VaultSnapshot<br/>(read once at boot)"]
    CFG["parse_config / provider credential resolution<br/>embedding & graph credentials"]
    SR["SecretRegistry<br/>(masking set)"]
    EM["Emitters<br/>react_loop · builtin_executor · llm_client<br/>scheduler · supervisor · modules"]
    CH["structlog chain<br/>identity → boot fields → extra fields → redact(free text) → cap"]
    SQ["SQLiteQueueHandler → SqliteLogWriter"]
    PR["agent.log prose handler"]
    SC["StartupCollector<br/>(WARNING+, until startup finishes)"]
    TG["TelegramInterface<br/>_post_init: finish startup, send digest"]
    SG["secret_get"]
    SH["shell output masking"]
    LQ["log_query / log_detail<br/>(read-time masking)"]
  end
  DB[("agent_logs.sqlite<br/>events + new columns")]
  U(["Paired Telegram users"])
  VS --> CFG
  VS --> SG
  VS --> SR
  CFG --> SR
  EM --> CH
  SR --> CH
  SR --> SH
  SR --> LQ
  CH --> SQ --> DB
  CH --> PR
  CH --> SC --> TG --> U
  LQ --> DB
```

Diagram notes: lightweight C4-style component view of the single agent container (assumption: format and rigor follow earlier designs in this repo, e.g. `2026-11-17-provider-model-catalog`). `VaultSnapshot` and `SecretRegistry` are new; every vault reader goes through the snapshot; every masking consumer goes through the registry. The structlog chain stays the single rendering path for both sinks (ADR-0004).

## Goals / Non-Goals

**Goals:**
- Every record answers "which process, which run, which step, which call" through columns (`boot_id`, `trace`, `step`, `call_id`, `parent_call_id`).
- Every failure record carries a classified `error_type`, the full error text and `http_status` when known.
- The store can answer, with plain SQL and no `json_extract` for common questions: why X failed, a run's timeline, failures by tool/server/provider, what happened at the last startup, which sub-agent or plan step produced a record.
- One masking set, built at boot plus runtime registrations, serves all masking consumers.
- The vault is read once at boot and distinguishes credentials from plain settings.
- Startup problems reach the operator in Telegram.

**Non-Goals:**
- `log_sql`, removal of `log_query`/`log_detail`, `search_text` and read-time masking (next change).
- Changing the compaction algorithm (only its warning frequency).
- Encrypting the vault (the snapshot is the future single decryption point, nothing more).
- Migrating or backfilling old rows.
- Changing the prose `agent.log` format beyond the fields it already renders.

## Decisions

### D1. `VaultSnapshot`: one parse, one owner

New module `vault.py` with an immutable `VaultSnapshot` built once in `main.py` before `parse_config`.

| API | Meaning |
|---|---|
| `VaultSnapshot.load(path) -> VaultSnapshot` | Read, parse and validate; raises `ConfigError` with an actionable message |
| `VaultSnapshot.empty()` | No vault configured / file absent where allowed |
| `get(key) -> VaultEntry \| None` | `VaultEntry(value: str, section: Literal["secrets","values"])` |
| `secret_values() -> tuple[str, ...]` | `[secrets]` values (legacy flat keys included) |
| `legacy_flat: bool` | Legacy flat layout detected |
| `short_secret_keys(min_len=6) -> tuple[str, ...]` | `[secrets]` keys whose value is shorter than `min_len` |

Validation (all `ConfigError`, message names the key or table and the fix):

| Input | Result |
|---|---|
| Only `[secrets]` and/or `[values]` tables, string values | Accepted |
| Only top-level string keys, no tables | Accepted as `[secrets]`; `legacy_flat = True` → one WARNING `Vault uses the legacy flat format; all keys are treated as [secrets]. Move them under [secrets] or [values].` |
| Empty file | Accepted, empty |
| Any other table (e.g. `[jira]`) | `Vault table [jira] is not supported: move its keys under [secrets] or [values].` |
| Top-level keys mixed with `[secrets]`/`[values]` | `Vault mixes top-level keys with [secrets]/[values] sections: move key 'X' into a section.` |
| Same key in both sections | `Vault key 'X' appears in both [secrets] and [values]; key names must be unique.` |
| Non-string value (top-level or in a section), nested table inside a section | `Vault key 'X' must be a string (got int).` |
| Invalid TOML / unreadable file | Existing errors unchanged |

Readers rewired to the snapshot: `parse_config(raw, vault=snapshot)` (replaces `vault_file` loading; the `vault_file` keyword remains as a thin adapter that builds a snapshot, for existing tests and CLIs), `resolve_provider_connection(..., vault=snapshot)`, `graph_memory` and `embedding_client` credential helpers, `BuiltinExecutor` (`secret_get`), `_read_vault_secrets` (removed; masking sources come from D2). The snapshot is passed explicitly through `ExecutorPaths`/factory arguments (composition root rule); no module-level global.

Alternatives: keep `parse_vault_content` and add a section flag per call site (rejected: six parsers of one file, no single validation point); a module-level cached loader (rejected: hidden global, hard to test, violates composition-root wiring).

### D2. `SecretRegistry`: the single masking set

New class in `secret_masking.py`, created in `main.py`, passed to `setup_logging`, `BuiltinExecutor` (shell and read-time masking) and `mcp_oauth`.

- **Boot sources**: `snapshot.secret_values()`; resolved values of config fields declared as credentials; every value of MCP server `env` and `headers` maps.
- **Runtime source**: `register_secret(value)`, called by `mcp_oauth` whenever it obtains or refreshes an access/refresh token.
- **Views**: `log_needles()` — values with length ≥ 6, used by the write-time redactor; `all_needles()` — every non-empty value, used by shell-output masking and `log_query`/`log_detail` read-time masking (preserving their current no-minimum behaviour).
- **Concurrency**: values held in a lock-protected set; needle tuples are rebuilt on registration and published by reference swap, so the redactor reads without locking.
- **Startup warning**: `[secrets]` keys from `snapshot.short_secret_keys()` produce one WARNING `Vault [secrets] keys shorter than 6 characters are not masked in logs: K1, K2` (key names only).

Credential declaration: config dataclass fields carry `field(metadata={"secret": True})` — provider `api_key`, Telegram `bot_token`, embedding/graph-memory API keys, MCP OAuth client secrets and any other credential field found while tagging. `iter_secret_values(app_cfg)` walks the parsed `AppConfig` and yields resolved values (after `env:`/`sec:` expansion). A test enumerates all config dataclass fields and fails when a name matches `(?i)(key|token|secret|password|passwd|credential|auth)` but the field is neither tagged nor in an explicit allowlist (e.g. `max_tokens`, `compaction_threshold_tokens`).

Alternatives: separate needle sets per consumer (rejected: drift between consumers); regex-based detection of credentials (rejected as primary mechanism: false positives; may be added later as a backstop).

### D3. Redaction and field caps in the processor chain

Processor order (shared by both sinks, native and foreign records): `merge_contextvars → add_boot_fields → add_log_level → add_logger_name → TimeStamper → ExtraAdder → EventRenamer → redact_free_text → cap_free_text → bound_scheduled_selector_warning`.

- `add_boot_fields` injects process-constant `boot_id` (uuid4 hex) and `pid` set once by `setup_logging`. A processor, not contextvars, so worker threads always carry them.
- `structlog.stdlib.ExtraAdder` is added so stdlib `logger.warning(msg, extra={...})` fields reach the event dict (today the foreign chain at `agent_logging.py:183-190` drops them). It runs before redaction, so `extra` values are masked like any other field. Structured failure records are nevertheless emitted through the structlog-aware helper `log_failure` (D8), so modules do not depend on `extra=` conventions.
- `redact_free_text` masks every string value except the never-masked keys: `ts, level, logger, agent, trace, prompt_id, event_type, boot_id, pid, call_id, parent_call_id, step, tool, server, model, provider, error_type, outcome, introspection, dur_ms, exit_code, http_status, tokens_in, tokens_out, job, job_run_id`. Nested values (lists/dicts) are masked recursively as today.
- `cap_free_text` runs after masking, so truncation never splits an unmasked secret. Caps: `msg`, `args`, `goal` at 8,000 characters (`…[+N chars]`); `err` at 65,536 characters — the same bound `log_detail` serves at full fidelity (ADR-0032), so the full error text and stack traces are preserved for every realistic failure while a runaway payload cannot bloat the store. Emitters never truncate before logging; the one existing pre-truncation (`tool_formatting._compact_args_repr` per-value 60-char cut) receives already-masked arguments (D5).

### D4. Correlation identity

| Field | Source | Binding |
|---|---|---|
| `boot_id`, `pid` | `setup_logging` | `add_boot_fields` processor (process-wide) |
| `step` | `react_loop` after `state.step += 1` (`react_loop.py:1657`) | structlog contextvar `step`, rebound each step, cleared at run end |
| `call_id` | `new_call_id()` (12 hex chars) generated at TOOL_START / LLM_CALL | contextvar bound for the duration of the call, so records emitted inside the call (shell, MCP client, module warnings on the same thread) carry it; restored on exit |
| `parent_call_id` | the `call_id` current when a sub-agent or plan step is submitted | captured on the submitting thread into `SubmissionRequest`/plan step context; passed to `bind_run_context(..., parent_call_id=...)` on the worker thread; the child run clears inherited `call_id`/`step` |

`bind_run_context` gains `parent_call_id` and resets `step`/`call_id`. Records emitted on threads without a bound call (MCP asyncio loop thread, SQLite writer) simply lack `call_id`; their own lifecycle records carry it.

### D5. Lifecycle event content

`LogEvent` gains `LLM_END`, `BOOT_BEGIN`, `BOOT_END` (13 members, still closed). Field sets (identity `ts, level, logger, agent, trace, prompt_id, boot_id, pid` always present when known):

| Event | Level | Fields |
|---|---|---|
| BOOT_BEGIN | INFO | `agent_name` — emitted by `main.py` right after `setup_logging` |
| BOOT_END | INFO (WARNING when errors > 0) | `dur_ms`, `warnings`, `errors` — emitted by `finish_startup()` (D11) when startup is complete; counts come from `StartupCollector` |
| RUN_BEGIN | INFO | `model`, `provider`, `goal`, `label`, `job` (scheduled tag), `parent_call_id`, `plan_step` (plan-step and diagnostic runs) |
| RUN_END | INFO | `model`, `steps`, `dur_ms`, `outcome` (`done`/`failed`/`cancelled`), `tool_calls`, `tool_failures`, `llm_calls` |
| STEP_BEGIN / STEP_END | DEBUG | unchanged (`step`, `model`) |
| LLM_CALL | INFO | `call_id`, `step`, `model`, `provider` |
| LLM_END | INFO | `call_id`, `step`, `model`, `provider`, `dur_ms`, `tokens_in`, `tokens_out`, `finish_reason` (last three when the provider reports them) |
| LLM_FAILED | ERROR | `call_id`, `step`, `model`, `provider`, `dur_ms`, `error_type`, `http_status`, `err` (fixed category, e.g. `cancelled`, `unexpected_error`; never provider text). `cancelled` (ERROR) for a client/provider cancellation error. Not emitted when a non-cancellation `Exception` races a requested cancel (a classified failure is converted to the cancellation error, an unclassified one propagates as the same object) or for a `BaseException` that is not an `Exception`; an unclassified exception with no cancel requested is recorded as `unexpected_error` and propagates as the same object |
| TOOL_START | INFO | `call_id`, `step`, `tool`, `server` (MCP), `args` |
| TOOL_END | INFO | `call_id`, `step`, `tool`, `server`, `args`, `dur_ms`, `exit_code`, `cancelled` (cancel path only: `exit_code = -1`, `dur_ms` from deferral to cancel) |
| TOOL_FAILED | ERROR | `call_id`, `step`, `tool`, `server`, `args`, `dur_ms`, `exit_code`, `error_type`, `err`, `http_status` |

Details:
- **Arguments**: `args = _compact_args_repr(tool, mask_structure(args, registry.log_needles()))`. For `log_query`/`log_detail`, `args` is `fp=<12-hex sha256 of canonical JSON>` and TOOL_END adds `rows` (result count); for `secret_get`, only `key` (already the case in the formatter).
- **Never logged**: tool result payloads (only `exit_code`, `error_type`, `err`).
- **`err` never empty**: when a failed result has no `error` text, `err` = the masked last 20 lines of stderr/output if present, else `"exit_code=<n>; no error text"`.
- **LLM usage and finish reason**: `ChatResponse` (`interfaces.py:63-72`) carries neither, and the text path returns a plain `str`, so neither travels in the return value. `_logged_chat_invocation` opens a per-invocation accumulator (contextvar) `CallStats(tokens_in, tokens_out, finish_reason)`. The existing `track_usage(prompt, completion)` callback that adapters already receive (`llm_client.py:518`) also adds into the accumulator, and a new `track_finish(reason)` callback is passed the same way; each adapter calls it with the provider's finish/stop reason when the response exposes one. LLM_END emits whatever the accumulator holds; absent values are omitted.
- **Counters for RUN_END**: `_LoopState` counts tool calls, tool failures and LLM calls as the loop dispatches them.
- **Run outcome**: `done` on normal finish, `cancelled` on cancellation, `failed` on any terminal error path.
- **`server`**: MCP tool spans receive the server name from the tool registry entry.
- **Confirm/cancel paths**: when `execute()` defers a call (`requires_confirmation`), the pending-confirmation entry stores the call's logging context (`call_id`, `step`, `trace`, `agent`, `prompt_id`, `introspection`). `confirm()` and `cancel()` re-bind that context for the duration of the confirmed operation and its TOOL_END/TOOL_FAILED, so the deferred completion carries the same `call_id` and identity as its TOOL_START even when it runs on another thread.
- **Plan execution**: the `plan` action is recorded as a tool call (`tool = "plan"`) with TOOL_START/TOOL_END/TOOL_FAILED in `_run_plan`, giving it a `call_id`. Every plan-step and diagnostic sub-agent run binds `parent_call_id` to that call and carries `plan_step` (the step id) on its RUN_BEGIN (in `extra`). The plan call counts toward RUN_END `tool_calls`; it ends with TOOL_FAILED (counted in `tool_failures`) exactly when the existing plan outcome is unsuccessful (`plan_success` false in `_run_plan`), otherwise TOOL_END — the same success notion the existing tool trace uses.

### D6. `error_type` and `http_status` classification

Helper `classify_failure(exc_or_result) -> FailureInfo(error_type, http_status, message)` in `agent_logging`:

| Input | `error_type` | `http_status` |
|---|---|---|
| Result dict with non-empty `error_type` (existing tool convention, e.g. `config_error`) | that value | `result["http_status"]` if present |
| Exception with a string `code` attribute matching `^[a-z][a-z0-9_]*$` (e.g. `ModelDiscoveryError`) | `code` | `exc.http_status` or `exc.response.status_code` if present |
| Exception with `response.status_code` (httpx, provider SDKs) | exception class name | `response.status_code` |
| Any other exception | exception class name | — |
| Failed result without `error_type` | `tool_error` | — |

`ModelDiscoveryError` gains optional `http_status` and `cause` (exception class name) captured where it wraps HTTP failures (`model_discovery.py:100-101`, `:170`). It still never retains the HTTP exception, its message or the request URL (its existing contract, `model_discovery.py:29-35`): provider URLs can carry credentials that are not registered secrets (e.g. query-string keys), so discovery logs only the code, the HTTP status, the cause class and the HTTP reason phrase (from the response status line, e.g. `httpx.Response.reason_phrase`, never the response body).

### D7. Store schema and mapping

- `SCHEMA_DDL` gains the 16 columns: `boot_id TEXT, call_id TEXT, parent_call_id TEXT, step INTEGER, tool TEXT, server TEXT, model TEXT, provider TEXT, error_type TEXT, outcome TEXT, introspection INTEGER, dur_ms INTEGER, exit_code INTEGER, http_status INTEGER, tokens_in INTEGER, tokens_out INTEGER`, and indexes `idx_boot_id`, `idx_call_id`, `idx_tool`, `idx_error_type` (partial `WHERE … IS NOT NULL`).
- `_init_schema` adds missing columns with `ALTER TABLE events ADD COLUMN` after reading `PRAGMA table_info(events)`, then creates indexes. Existing rows stay NULL.
- `WIDE_COLUMNS` becomes the full column tuple; `record_to_row` moves these keys out of `extra`; integer columns accept only `int` (bools and non-integers stay in `extra`); the legacy key `exit` maps to `exit_code` (keeps `backfill_log_store.py` imports meaningful). `introspection` is declared `INTEGER NOT NULL DEFAULT 0` (SQLite allows this in `ADD COLUMN` with a constant default), so every row — old or new — holds `0` or `1` and `introspection = 0` selects ordinary records uniformly.
- `row_to_record` merges non-NULL columns as top-level keys (unchanged shape for consumers).
- `log_query`'s `tool` filter becomes `(tool = ? OR json_extract(extra,'$.tool') = ?)` so old rows still match.

### D8. Error-cause capture

Rules (normative in `log-error-cause-capture` spec): no silent code collapse; a structured WARNING before an exception conversion; `error_type` and message on handled-and-continued failures; facts as fields; a WARNING for steps that end without an accepted action. Implementation: helper `agent_logging.log_failure(name, msg, failure, *, level=WARNING, **fields)` emits through a structlog bound logger for logger `name` (the same mechanism `log_event` uses), so `error_type`, `http_status` and the extra fields are event-dict keys and reach the store columns; it never depends on stdlib `extra=`. A message is included only where the component's contract allows it (see discovery below).

First fixes:

| Site | Change |
|---|---|
| `model_discovery.py:100-101`, `:170` | Log WARNING `Model discovery request failed` with `provider`, `error_type`, `http_status`, `cause` (exception class) and the HTTP reason phrase — never the exception message or URL — before raising `ModelDiscoveryError(code, http_status=…, cause=…)` |
| `model_registry.py:702-705` | Keep the specific code: add discovery codes (`provider_request_failed`, `authentication_required`, `invalid_endpoint`, `invalid_response`, `invalid_pagination`, `pagination_cycle`, `pagination_limit`, `discovery_timeout`, `duplicate_model`, `unsupported_adapter`, `clock_failed`) to `_SAFE_ERROR_CODES`; `discovery_failed` remains only for non-`ModelDiscoveryError` exceptions; carry `http_status` in the refresh report |
| `main.py:835` | Startup warning includes the specific code and HTTP status as fields |
| `scheduler.py:~1923-1930` | Registration failure logs `error_type` and message, not only the class name |
| `context_manager.py:~347` | Compaction failure logs `error_type` and message |
| `react_loop` parse/rejection paths | WARNING `Step ended without an accepted action` with `step`, `reason` (`unparseable_response`, `rejected_action`, `empty_response`) |
| `builtin_executor` failed results | `err` fallback (D5) |

Class-free exceptions (apply-time amendment, 2026-12-17): two sites forbid logging anything derived from the exception, even its class: an unexpected scheduled-job spawn exception (`scheduler._log_spawn_exception`, fixed `error_type = "launch_failed"`) and an unexpected exception from a Telegram `/models` refresh (`telegram_commands._capture_models_catalog`, fixed `error_type = "catalog_refresh_failed"`). Telegram class-only registry helpers log the registry code as `error_type` and add the exception class as `cause` when the two differ. `/models` refresh logs one class-only warning per stale provider through the shared `model_registry.log_refresh_failures`, the same helper as the startup warning.

Sweep (one task per group): (a) `llm_client`, `model_*`, `embedding_client`; (b) `mcp_client`, `mcp_oauth`, `tool_registry`; (c) `scheduler`, `sub_agent_supervisor`, `execution_plan`, `context_manager`, `react_loop`, `agent_controller`; (d) `telegram_*`, `builtin_tools/*`. Each group: every `except` that continues work is checked against the rules; fixes add fields, never new behaviour.

### D9. Noise reduction

| Record | Change |
|---|---|
| `STEP_BEGIN` / `STEP_END` | DEBUG (root level INFO → not stored by default) |
| `Starting (model: …)` / `Done in …` (`agent_controller.py:1302,1309`) | Removed; RUN_BEGIN/RUN_END carry the data |
| `spawn_agent: [..] done` (`sub_agent_supervisor.py:787`) | Removed (duplicate of child RUN_END) |
| `spawn_agent: [..] failed/cancelled` | Kept, with `error_type`/`err` fields |
| `Running scheduled job …` (`scheduler.py:2123`) | Kept, with `job` and `job_run_id` fields |
| `MCP [..] tokens written to disk (scope=…)` (`mcp_oauth.py:167`) | DEBUG, scope list removed |
| `Context size ~N tokens exceeds threshold …` (`context_manager.py:342`) | Once per run (flag on the run's compaction state) |
| `log_query: trace=… text=…` (`secrets_log.py:321`) | Removed |
| Third-party loggers | Add `httpcore` and `mcp.client` to the existing WARNING list (`agent_logging.py:369`) |

### D10. Introspection marking

`INTROSPECTION_TOOLS = frozenset({"log_query", "log_detail"})` in `builtin_executor`. `execute()` binds contextvar `introspection=1` before emitting TOOL_START when the tool is in the set and unbinds after TOOL_END/FAILED, so every record of that call (including warnings from the handler) carries it. Combined with D5 argument fingerprinting and D9 audit-line removal, no introspection record contains the query text.

### D11. Startup warning digest

```mermaid
sequenceDiagram
  participant M as main.py
  participant L as setup_logging
  participant C as StartupCollector
  participant T as TelegramInterface
  participant U as Paired users
  M->>L: setup_logging(boot_id, registry)
  L->>C: attach (root handler, WARNING+, masked JSON formatter)
  M->>M: emit BOOT_BEGIN
  M->>M: vault, config, catalog, MCP, scheduler init (warnings captured)
  M->>T: run(finish_startup=callback)
  T->>T: _post_init: register bot commands (warnings captured)
  T->>T: await startup notice flush (≤ 30 s, never cancelled; warnings captured)
  T->>C: finish_startup() → close(), snapshot(warnings, errors, lines)
  T->>T: emit BOOT_END(dur_ms, warnings, errors)
  T->>U: digest to each authorized user (when lines exist)
```

- **Window**: from `setup_logging` until startup is finished. With Telegram, `finish_startup()` is called at the end of `_post_init`, after bot-command registration was attempted (success or failure) and after the startup notice flush has ended (normally or with an error) or `_STARTUP_NOTICE_FLUSH_TIMEOUT_S` (30 s) has passed, whichever comes first (`asyncio.wait`, so the flush is never cancelled; at the bound it keeps running as tracked work owned by shutdown and its later warnings are not counted). Apply-time amendment (2026-12-17, REQ-06): previously the flush was only started, not awaited. When startup stops or fails before `_post_init` runs, `main._run` ends startup on exit: `finish_startup()` is registered on its root `ExitStack` (unwound before the log store is flushed), so BOOT_END is still recorded and nothing is delivered. `finish_startup()` is idempotent, so the normal path emits one BOOT_END. Apply-time amendment (2026-12-16): the original text assumed a Telegram-disabled mode, which does not exist (`[telegram] bot_token` is required and `main._run` always runs `TelegramInterface`); the early-exit path is the only case where post-init never ends startup.
- **`StartupCollector`**: a root-logger `logging.Handler` (so isolated component loggers with `propagate = False` — the graph-memory log and the log store writer's `sqlite_log_writer` — are not collected) using the same `ProcessorFormatter` + JSON rendering as `SQLiteQueueHandler`, so captured messages are already masked. It counts every WARNING and ERROR/CRITICAL record (unbounded counters) and stores at most 200 records for the digest; `close()` detaches it. BOOT_END's `warnings`/`errors` equal the collector's counters, so they always match the digest header.
- **Digest text**: header `⚠️ Started with N warning(s), M error(s)`; lines grouping the retained records by `(logger, msg)` with `×count` (`×1` for a singleton), ordered by first occurrence, each line ≤ 200 chars, at most 10 lines, then `…and K more (see logs)`.
- **Delivery**: `_post_init` runs inside the bot's event loop, so the digest is sent directly with `bot.send_message` to each id in `allowed_ids` (per-recipient failures logged as WARNING after the collector is closed), followed by one INFO with the recipient count. No warnings/errors → nothing sent. No authorized users → INFO `startup digest not sent: no recipients`. Startup ending before post-init → no delivery, records remain in the log.

### D12. `secret_get` with sections

- `[values]` key → result returned immediately (no confirmation); TOOL_START/END still emitted; value never logged.
- `[secrets]` key → existing confirmation flow; after approval the value comes from the snapshot.
- Unknown key → unchanged behaviour: confirmation first, then `not found` after approval. Only `[values]` membership is checked before confirmation; a key that is not in `[values]` always goes through confirmation, so the model cannot probe which secret names exist.

## Risks / Trade-offs

- [Contextvars do not follow work onto other threads] → `boot_id`/`pid` via processor; `parent_call_id` passed explicitly at the two thread hops (supervisor, plan executor); remaining cross-thread records lack `call_id`, which is acceptable because their lifecycle records carry it.
- [Vault layout validation breaks existing vaults with extra tables or non-string values] → actionable startup errors naming the key/table; legacy flat vaults keep working with a warning; README migration section.
- [Rollback after migrating the vault to sections] → the previous release rejects table values; rollback requires restoring the flat vault (documented in Migration Plan).
- [`exit` → `exit_code` rename breaks readers] → `record_to_row` maps legacy `exit`; `log_query` descriptor/tests updated; old rows keep `exit` inside `extra`.
- [`log_query` `tool` filter on mixed old/new rows] → OR predicate over column and `extra`.
- [Masking only free-text fields could miss a secret placed in a classification field] → those fields are produced by our code from controlled values (names, codes, numbers); the never-masked list is fixed and tested.
- [6-char minimum leaves short secrets visible in logs] → startup warning names the keys; shell and read-time masking keep no minimum.
- [Larger rows (args, full err)] → 8,000-char cap for `msg`/`args`/`goal`, 65,536 for `err`; STEP markers no longer stored offsets the growth.
- [Startup collector holds records in memory] → bounded to 200 stored records (counters unbounded) and detached by `finish_startup()`.
- [`ExtraAdder` copies every stdlib `extra=` attribute] → internal markers (`scheduled_selector_warning`) are removed by the processor that consumes them; any other `extra=` key is an intentional field.
- [Error-cause sweep scope creep] → sweep limited to logging fields for `except` blocks that continue work; no behaviour changes.
- [Credential tagging misses a field] → name-pattern test with explicit allowlist fails the build.

## Migration Plan

1. Deploy: on first start the store gains columns and indexes (`ALTER TABLE ADD COLUMN`, O(1) per column in SQLite); old rows remain readable with NULLs.
2. Vault: legacy flat vaults work unchanged and produce one startup warning (also in the Telegram digest). Operators move keys under `[secrets]`/`[values]` at their convenience; vaults with other tables or non-string values must be fixed before the new release starts.
3. Rollback: the previous release still writes and reads the migrated store (explicit-column INSERT; extra columns ignored), but rows written by this release are only partially visible to the old `log_query`: it maps only the eight original columns and reads `tool`, `dur_ms`, `model`, `exit` from `extra`, so those fields are missing from returned records and its `tool` filter does not match new rows. A sectioned vault must be converted back to flat top-level keys before rollback.
4. Docs: README vault section (format, restart requirement, `[values]` without confirmation), logging fields reference, `config.toml.example`, AGENTS.md logging notes.

## Open Questions

- ADR supersession for the adr step: ADR-0003 (flat vault format) is superseded by the sectioned format; ADR-0023's "closed at ten members" and ADR-0025's column set are amended; ADR-0004's redaction-layer statement is refined (single registry, free-text fields, write-time minimum). ADR-0032 is respected, not amended: the write-time `err` cap equals its 65,536-character full-fidelity bound, so `log_detail` still returns complete error text. ADR-0002's confirmation-before-lookup intent is already superseded by ADR-0003 but lives on in the `vault-runtime-lookup` spec, which this change modifies.
- None blocking implementation.
