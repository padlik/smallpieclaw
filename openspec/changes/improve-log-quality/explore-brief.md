# Explore brief — improve-log-quality

Scope: logging itself (what is recorded, how, and how secrets are kept out).
Log *searching* (`log_sql` replacing `log_query`/`log_detail`) is a separate,
later change and is out of scope here.

## Evidence (agent_logs.sqlite, 5,866 rows, 2026-11-10..12-10)

- Run `r-742fe371` spent 57 steps (38 log_query, 11 log_detail, 7 shell) on
  "OpenAI models list not loaded"; the only record was `#20699 Model catalog
  refresh failed for provider openai (discovery_failed)`. Root cause dropped by
  `model_discovery.py:100-101` (`except Exception → provider_request_failed
  from None`) and `model_registry.py:702-705` (collapses every code except
  incomplete/invalid_inventory into `discovery_failed`).
- STEP_BEGIN/STEP_END = 1,341 rows (~23%); 2,019 rows have empty `extra`;
  917 rows have no trace, 755 no agent.
- LLM_CALL carries only `model`; there is no LLM end event. TOOL_START = `{tool}`;
  TOOL_END/FAILED = `{tool, dur_ms, exit, err}`; no call id, step or args;
  2 shell TOOL_FAILED rows have empty `err`.
- Duplicates of RUN_* in prose: `Starting (model: …)` (150), `Running scheduled
  job …`, `spawn_agent: … done`, `Done in …`.
- Noise: 110 × `MCP […] tokens written to disk (scope=…)`; compaction WARNING
  `Context size ~N tokens exceeds threshold` fired on every step (134 rows).
- Self-pollution: 57 `log_query: trace=… text=…` INFO audit rows; each search
  for a term creates a new row matching that term.

## Rejected alternatives (and why)

| Alternative | Why rejected |
|---|---|
| Remove `secret_get`, inject secrets by name | User decision: keep `secret_get`. |
| Reload vault on file change (mtime watch) | Vault is read once at boot; must work for an encrypted vault. |
| Drop the 6-char masking minimum | Substring masking of short values erases ordinary text and corrupts generated fields. |
| Merge STEP_BEGIN/END into one STEP_END | Every tool/LLM event carries `step`; DEBUG is cheaper and reversible. |
| Keep new fields only in `extra` | Correlation/classification/measure fields are what analysis joins and groups on; columns are simpler for SQL and small models. |
| Unknown vault tables → warning | User decision: startup error (dead data that may hold credentials). |
| Read-time masking in log tools | Replaced by one write-time gate (read-time removal itself lands with `log_sql`). |
| Re-create table / migrate old rows | Old records are not needed (plain-text copies exist); `ALTER TABLE ADD COLUMN`, old rows stay NULL. |

## Final decisions — full tables

### Vault format (TOML)
| Element | Rule |
|---|---|
| `[secrets]` | Flat table of string values; masked in logs and shell output; `secret_get` requires confirmation. |
| `[values]` | Flat table of string values; never masked; `secret_get` returns without confirmation. |
| Key names | Unique across both tables; duplicate → startup error. |
| `sec:KEY` (config) and `secret_get(key)` | Resolve from either table by bare name. |
| Legacy flat top-level string keys (no tables) | Treated as `[secrets]`; one WARNING per startup asking to migrate. |
| Mixing flat top-level keys with `[secrets]`/`[values]` | Startup error. |
| Any other table (e.g. `[jira]`) or non-string value | Startup error naming the table/key. |
| Read model | One `VaultSnapshot` built once at boot in `main.py`; never re-read. Editing the vault requires restart. |

Vault readers to rewire to the snapshot (6): `main.py:269 _read_vault_secrets`,
`config_schema.py:1378 parse_config (sec: expansion)`, `config_schema.py:1457
provider credential resolution`, `graph_memory.py:1515`,
`embedding_client.py:262`, `builtin_tools/secrets_log.py:140 _run_secret_get`.
(`_current_vault_secrets` in `secrets_log.py:545` stops re-reading the file and
returns the boot-time masking set; the `log_sql` change later removes it.)

### Masking (single gate, write time)
| Aspect | Rule |
|---|---|
| Sources | `[secrets]` values (incl. legacy flat); config fields tagged `metadata={"secret": True}` (resolved values, incl. `env:`/`sec:`); every value of MCP `env`/`headers` maps; values registered at runtime via `register_secret()` (OAuth access/refresh tokens). One shared masking set serves write-time masking, shell-output masking and the remaining read-time masking of `log_query`/`log_detail`. |
| Minimum length | 6 chars for write-time log masking only. `[secrets]` keys with shorter values → one startup WARNING listing key names only. Shell-output and read-time masking keep no minimum (current behaviour). |
| Fields masked | Free-text only: `msg`, `err`, `args`, `goal`, and any other string in `extra`. |
| Fields never masked | `ts, level, logger, agent, trace, prompt_id, event_type, boot_id, call_id, parent_call_id, step, tool, server, model, provider, error_type, outcome, introspection, dur_ms, exit_code, http_status, tokens_in, tokens_out`. |
| Order | Mask first, truncate/summarise second (args summaries, any length cap). |
| Never logged | Tool results; `secret_get` values (key only); introspection query text (fingerprint + row count only). |
| Third-party loggers | Already WARNING+: `httpx`, `telegram`, `telegram.ext`; added: `httpcore`, `mcp.client` (covers `mcp.client.*`). |
| Shell output masking (`shell.py:788`) | Uses the same shared masking set. |
| Config tagging check | Test fails when a config field whose name matches `key|token|secret|password|credential|auth` is not tagged (explicit allowlist for false positives such as `max_tokens`). Free-form maps (MCP `env`, `headers`): all values treated as secrets. |

### Store columns (`events` table)
| Group | Columns |
|---|---|
| Existing | `id, ts, level, logger, agent, trace, prompt_id, event_type, msg, extra, search_text` |
| Correlation (new) | `boot_id TEXT`, `call_id TEXT`, `parent_call_id TEXT`, `step INTEGER` |
| Classification (new) | `tool TEXT`, `server TEXT` (MCP server of an MCP tool), `model TEXT`, `provider TEXT`, `error_type TEXT`, `outcome TEXT` (RUN_END), `introspection INTEGER` (0/1) |
| Measures (new) | `dur_ms INTEGER`, `exit_code INTEGER`, `http_status INTEGER`, `tokens_in INTEGER`, `tokens_out INTEGER` |
| Stays in `extra` | `args`, `err`, `goal`, `finish_reason`, `tool_calls`, `tool_failures`, `llm_calls`, `pid`, `label`, `job`, `cancelled`, module-specific keys |
| New indexes | `boot_id`, `call_id`, `tool`, `error_type` |
| Migration | `ALTER TABLE ADD COLUMN` for missing columns at store open; existing rows NULL. Emitter key `exit` renamed `exit_code`. |

### Lifecycle event content
| Event | Fields (in addition to identity `ts, level, logger, agent, trace, prompt_id, boot_id`) |
|---|---|
| RUN_BEGIN | `model`, `provider`, `goal`, `label` (main/sa-id/job tag), `job` (scheduled tag, if any), `parent_call_id` (sub-agent/plan step) |
| RUN_END | `model`, `steps`, `dur_ms`, `outcome` (done/failed/cancelled), `tool_calls`, `tool_failures`, `llm_calls` |
| STEP_BEGIN / STEP_END | Unchanged fields; emitted at **DEBUG** |
| LLM_CALL | `call_id`, `step`, `model`, `provider` |
| LLM_END (new) | `call_id`, `step`, `model`, `provider`, `dur_ms`, `tokens_in`, `tokens_out` (when provider reports usage), `finish_reason` |
| LLM_FAILED | `call_id`, `step`, `model`, `provider`, `dur_ms`, `error_type`, `http_status` (when known), `err` |
| TOOL_START | `call_id`, `step`, `tool`, `args` (masked compact summary) |
| TOOL_END | `call_id`, `step`, `tool`, `args`, `dur_ms`, `exit_code`, `cancelled` (cancel path) |
| TOOL_FAILED | `call_id`, `step`, `tool`, `args`, `dur_ms`, `exit_code`, `error_type`, `err` (full text, never empty), `http_status` (when known) |
| BOOT_BEGIN (new) | `pid`, agent name — first record after logging setup |
| BOOT_END (new) | `dur_ms` (since BOOT_BEGIN), `warnings` count, `errors` count — startup complete |
| MCP tool records | additionally `server` |
| `plan` action | recorded as a tool call (`tool = "plan"`, TOOL_START/END/FAILED); plan-step and diagnostic runs carry `parent_call_id` = that call and `plan_step` (step id) on RUN_BEGIN |
| Every record | `boot_id` (uuid4 hex, bound at process start), `pid` (extra) |

`LogEvent` grows from 10 to 13 members (adds `LLM_END`, `BOOT_BEGIN`, `BOOT_END`) — amends ADR-0004/0023.
`error_type` = the failing component's stable snake_case code when defined (e.g. `provider_request_failed`), otherwise the exception class name (e.g. `ConnectTimeout`).
Vault non-string values → startup error (previously tolerated by `main.py:_read_vault_secrets`).
Read-time masking in `log_query`/`log_detail` stays until the `log_sql` change but uses the shared boot-time masking set.
`BOOT_END` `warnings`/`errors` counts are computed from the same records the startup digest collects.
`Running scheduled job …` is kept (it marks job launch before admission; a failed admission has no RUN_BEGIN) but gains structured `job`/`job_run_id` fields. Removed duplicates: `Starting (model: …)`, `Done in …` (agent_controller), `spawn_agent: … done` (success duplicate of RUN_END). `spawn_agent: … failed/cancelled` stay, with `error_type`/`err` fields.

### Error-cause rules (all modules)
1. Never collapse a specific code into a generic one without logging the original.
2. Before converting an exception (`raise … from None`), log one structured WARNING with `error_type`, exception class/message and `http_status`.
3. Every `except` that continues work logs `error_type` + message unless the condition is expected and documented.
4. Values move from prose into fields (`provider`, `model`, `server`, `tool`, `http_status`, `dur_ms`, `count`).
5. A step that ends without an accepted action (unparseable / rejected) logs a WARNING with `step` and reason.

Known first fixes: model discovery + registry; `scheduler.py:~1923-1930`
(registration error: class name only); `context_manager.py:~347` (compaction
failure: type name only); shell TOOL_FAILED with empty `err`.
Sweep groups: (a) llm_client, model_*, embedding_client; (b) mcp_client,
mcp_oauth, tool_registry; (c) scheduler, sub_agent_supervisor, execution_plan,
context_manager, react_loop, agent_controller; (d) telegram_*, builtin_tools/*.

### Noise
| Record | Action |
|---|---|
| `Starting (model: …)`, `Done in …`, `spawn_agent: … done` | Remove; data carried by RUN_BEGIN/RUN_END fields |
| `Running scheduled job …` | Keep (launch precedes admission); add `job`, `job_run_id` fields |
| `MCP […] tokens written to disk (scope=…)` | DEBUG, scope list dropped |
| STEP_BEGIN / STEP_END | DEBUG |
| Compaction `Context size ~N … compacting…` | Once per run (compaction behaviour itself unchanged) |
| `log_query: trace=… text=…` audit line | Removed |

### Introspection marking
`introspection = 1` set by the built-in dispatcher for tools in a fixed set
(`log_query`, `log_detail`) on their TOOL_START/END/FAILED and any record
emitted while they execute (contextvar). Their arguments are logged as a
fingerprint + result row count, never the query text.

### Startup warning digest (Telegram)
| Step | Behaviour |
|---|---|
| Collect | Handler attached at process start captures WARNING+ records (post-masking) from all loggers. |
| Window end | Telegram `_post_init`; handler detached afterwards (runtime warnings are never digested). |
| Send | One message to authorized (paired) users via the existing pre-loop notice path (`enqueue_scheduled_notice`/`_flush_scheduled_notices` pattern); grouped duplicates with counts, max 10 lines + "…and N more (see logs)". |
| Nothing to send | No warnings → no message; Telegram disabled or no paired users → log only. |

## Cross-module data flows
- `main.py` → builds `VaultSnapshot` → passes to `parse_config` (sec: expansion), `resolve_provider_connection`, embedding/graph factories, `BuiltinExecutor` (secret_get, shell masking), `setup_logging` (masker needles).
- `main.py` → `setup_logging(boot_id, masker sources)` → binds `boot_id`/`pid` as process-wide context → every record.
- `react_loop` step counter → contextvar `step` → read by `llm_client._logged_chat_invocation` and tool lifecycle emitters.
- Tool lifecycle (`builtin_executor.execute/confirm/cancel`, `react_loop._tool_span`) generate `call_id`; sub-agent spawn and plan steps bind it as `parent_call_id` for the child run.
- `mcp_oauth` token acquisition → `register_secret(token)` → masker.
- `record_to_row` maps new column keys; `row_to_record` merges them back (log_query unchanged behaviour).
- Startup collector → `TelegramInterface._post_init` → digest send.

## Open questions
None blocking. Deferred to the `log_sql` change: views, query tool, removal of
`log_query`/`log_detail`, `search_text` and read-time masking.
