# Structured Event Logging Specification

## Purpose

Define the structured-primary dual-sink logging behaviour: a machine-readable SQLite log store (`agent_logs.sqlite`, primary — storage mechanics governed by the `sqlite-log-store` capability) written alongside the human prose log (`agent.log`, secondary) from one processor chain, carrying structured run identity, a closed event taxonomy, and secret redaction.

## Requirements

### Requirement: Structured JSONL event sink

The application MUST write a machine-readable structured log to the SQLite store (`agent_logs.sqlite`, see the `sqlite-log-store` capability for storage mechanics) alongside the human prose `agent.log`. Both sinks are written from the same log record so their content never drift.

Feature: Structured event logging
Rule: The SQLite store is the primary machine surface; `agent.log` is the retained secondary human surface. Every record emitted to one is emitted to the other — with the exception of components under component log isolation (see the component log isolation requirement), whose records route to their dedicated component log instead. The structured stream is no longer gzip-rotated; retention is time-based DELETE (see the `sqlite-log-store` capability).

#### Scenario: A log record is written to both sinks
- **GIVEN** the logging system is configured
- **WHEN** any component not subject to component log isolation emits a log record
- **THEN** a prose line is appended to `agent.log`
- **AND** the same record is stored as a row in `agent_logs.sqlite`
- **AND** the stored record contains at least `ts`, `level`, `logger`, and `msg` fields

#### Scenario: JSONL line is independently parseable
- **GIVEN** a record has been written to the SQLite store
- **WHEN** a reader retrieves that record's row and parses its fields (including the `extra` JSON)
- **THEN** parsing succeeds without depending on any other row

### Requirement: Structured run identity on every record

Run identity — the trace id (`r-<hex>`), the agent label, the source tag, and the prompt id — MUST be present as structured fields on the log record, not only as text inside the message. Both formatters render identity from those fields.

Rule: Identity is ambient logging context (observability), sourced from context-local state; correctness-critical trace propagation remains explicit and unchanged.

#### Scenario: Identity appears as JSON fields
- **GIVEN** a run with trace id `r-9f3c` executing under agent label `sa-1a2b` with prompt id 7
- **WHEN** that run emits a log record
- **THEN** the stored record includes `trace = "r-9f3c"`, `agent = "sa-1a2b"`, and `prompt_id = 7` as fields
- **AND** the `agent.log` line still renders the human prefix `[sa-1a2b r-9f3c]`

#### Scenario: Identity present without a manually threaded prefix
- **GIVEN** a call site that does not pass an explicit log prefix argument
- **WHEN** it emits a record during an active run
- **THEN** the record still carries the current `trace`, `agent`, and `prompt_id` fields

#### Scenario: Sub-agent logs inherit the parent prompt id
- **GIVEN** a sub-agent spawned during prompt #7 runs on a pool thread
- **WHEN** the sub-agent's supervisor calls `bind_run_context` before `runner.run(task)`
- **THEN** the sub-agent's stored records carry `prompt_id = 7`
- **AND** the sub-agent's records are correlatable with the main agent's records by `prompt_id`

#### Scenario: Missing run context degrades gracefully
- **GIVEN** a log record emitted outside any run context (e.g. during startup)
- **WHEN** the record is written
- **THEN** the run identity fields are absent or empty rather than causing an error
- **AND** the record still carries `boot_id` and `pid`

### Requirement: Closed event taxonomy at hot call sites

The application MUST provide a closed, enumerable set of event types and emit them with structured fields at the process start/finish of startup, the tool lifecycle, the LLM lifecycle, ReAct step/run boundaries, and error paths.

Rule: The event vocabulary is a fixed, discoverable contract so the agent can query by event type rather than by prose substring.

#### Scenario: Tool failure emits a structured event
- **GIVEN** a tool invocation that exits non-zero
- **WHEN** the failure is logged
- **THEN** the record carries `event_type = "TOOL_FAILED"` with structured `tool`, `exit_code`, and `dur_ms` fields

#### Scenario: Tool completion is recorded exactly once
- **GIVEN** a built-in tool invocation completes with a result dict
- **WHEN** the completion is logged
- **THEN** exactly one structured record (`TOOL_END` on success, `TOOL_FAILED` on failure) is emitted for that completion
- **AND** no unstructured prose record restating the same completion (tool name, success flag, error) is emitted

#### Scenario: Unexpected exception closes the span with a single record
- **GIVEN** a built-in tool invocation raises an unexpected exception
- **WHEN** the executor handles the exception
- **THEN** exactly one `TOOL_FAILED` record with `event_type`, `tool`, `dur_ms`, `exit_code`, `error_type` and `err` fields is emitted
- **AND** no additional `ERROR`-type record is emitted for the same failure

#### Scenario: LLM failure is recorded exactly once
- **GIVEN** an LLM chat request fails
- **WHEN** the failure is handled
- **THEN** exactly one `LLM_FAILED` structured record carries the model id, provider, duration, `error_type` and a fixed, non-sensitive `err` category
- **AND** no duplicate unstructured prose record restating the same failure is emitted

#### Scenario: Step boundary carries the active model
- **GIVEN** a ReAct step begins
- **WHEN** the step-begin event is emitted
- **THEN** the record carries `event_type = "STEP_BEGIN"` with structured `step` and `model` fields
- **AND** it is emitted at DEBUG level, so with the default INFO level it is not stored

#### Scenario: Run boundaries carry model, goal, and step count
- **GIVEN** a ReAct run starts and later finishes
- **WHEN** the run-begin and run-end events are emitted
- **THEN** the run-begin record carries `model`, `provider`, `goal` and `label` fields, and `job` when the run was launched by a scheduled job
- **AND** the run-end record carries `model`, `steps`, `dur_ms`, `outcome` (`done`, `failed` or `cancelled`), `tool_calls`, `tool_failures` and `llm_calls`

#### Scenario: Event vocabulary is closed and discoverable
- **GIVEN** the set of defined event types
- **WHEN** a component emits an event
- **THEN** the event value is one of the thirteen enumerated `LogEvent` members
- **AND** the full set of valid event values can be enumerated programmatically

#### Scenario: Non-hot call sites still log
- **GIVEN** a call site outside the hot set that emits a plain message
- **WHEN** the record is written
- **THEN** it appears in both primary sinks with identity fields, unless the call site belongs to a component with isolated component logging (see the component log isolation requirement)
- **AND** it simply has no `event_type` field

### Requirement: Secret redaction in logs

Known secret values MUST be redacted from both the prose message and the structured fields before either sink serializes the record. Tool results and values returned by `secret_get` MUST NOT be logged.

Rule: One masking set serves every masking consumer. Redaction runs at the shared processor layer so both sinks are covered uniformly.

#### Scenario: A vault secret value is scrubbed from structured fields
- **GIVEN** the vault contains `[secrets]` with an entry whose value is `S3CR3T`
- **AND** a log record whose `err` field contains `S3CR3T`
- **WHEN** the record is written
- **THEN** the stored record's `err` field does not contain `S3CR3T`
- **AND** the `agent.log` line does not contain `S3CR3T`

### Requirement: Component log isolation for optional background components

The application MUST route log records emitted by the optional background graph-memory component (logger name `graph_memory`) to a dedicated `graph_memory.log` file under the agent's XDG logs directory instead of the primary SQLite store / `agent.log` sinks. The component log MUST use the same daily gzip rotation and retention policy as the prose sink. Console (stdout) output for this component MUST be limited to WARNING+ — INFO and DEBUG records are file-only.

Feature: Structured event logging
Rule: Optional background components are operationally isolated. Their diagnostics are fire-and-forget enrichment, not run-scoped work: no trace/agent identity is bound for these records and no structured `event_type` events are emitted for them. Routing is static configuration of the `graph_memory` logger (propagation disabled, dedicated handlers) and is independent of whether graph memory is enabled in config. The one-time `backfill_graph_memory.py` CLI is unaffected — it configures its own logging and never touches the primary sinks. The structured store remains purely agent lifecycle — tool, LLM, step, and run events plus non-component diagnostics; component records never reach it. The `log-store-backfill` capability's CLI (`backfill_log_store.py`) is a distinct program and equally unaffected by this routing.

#### Scenario: Graph-memory records do not appear in the primary sinks
- **GIVEN** logging is configured for the agent
- **WHEN** the graph-memory component emits any record (e.g. store initialisation, batch processing, health warnings)
- **THEN** the record is appended to `graph_memory.log`
- **AND** no record from the `graph_memory` logger appears in the structured store or `agent.log`

#### Scenario: Graph-memory log uses the shared rotation policy
- **GIVEN** logging is configured with daily gzip rotation and a backup count
- **WHEN** `graph_memory.log` rotates at midnight
- **THEN** the rotated backup is gzip-compressed with a date suffix
- **AND** retention prunes backups using the same backup count as the prose sink

#### Scenario: Console shows only graph-memory warnings and errors
- **GIVEN** logging is configured with stdout output
- **WHEN** the graph-memory component emits an INFO record and then a WARNING record
- **THEN** only the WARNING record appears on stdout
- **AND** both records appear in `graph_memory.log`

#### Scenario: Component records carry no run identity by design
- **GIVEN** no `bind_run_context` call is made for the graph-memory worker thread
- **WHEN** the component emits a record
- **THEN** the record is written without error
- **AND** it carries no `trace` or `agent` identity fields (or empty ones)

#### Scenario: Routing is independent of component enablement
- **GIVEN** graph memory is disabled in config
- **WHEN** logging is set up
- **THEN** the `graph_memory` logger is still routed to `graph_memory.log`
- **AND** any incidental records from the module (e.g. the disabled notice) do not reach the structured store

#### Scenario: Backfill CLI is unaffected
- **GIVEN** `backfill_graph_memory.py` runs as a standalone CLI with its own `logging.basicConfig`
- **WHEN** it imports and uses `GraphMemoryStore`
- **THEN** its records flow to the CLI's own handler via the root logger
- **AND** the CLI never reads or writes the agent's `graph_memory.log` handlers

### Requirement: Calls are correlated by call id

Every tool call and every LLM request MUST receive a `call_id` that is unique within the process and is carried by its start record and its closing record. Records emitted on the same thread while the call executes MUST carry the same `call_id`.

Feature: Structured event logging
Rule: Start and end of an action, and a parent and its children, are joined by equality on identifiers, never by timestamp adjacency.

#### Scenario: Start and end of an LLM request share an id
- **GIVEN** the agent sends an LLM request at step 2
- **WHEN** the reply is returned
- **THEN** its LLM_CALL and LLM_END records carry the same `call_id` and `step = 2`
- **AND** that `call_id` differs from the `call_id` of every tool call in the run

#### Scenario: Records inside a call carry its id
- **GIVEN** a `shell` call logs an INFO record about its subprocess while executing
- **WHEN** that record is written
- **THEN** it carries the `call_id` of the `shell` call

#### Scenario: Parallel calls are distinguishable
- **GIVEN** two plan steps run the `shell` tool concurrently
- **WHEN** their records are written
- **THEN** each TOOL_START is paired with its own TOOL_END by `call_id` with no ambiguity

#### Scenario: Start and end of a tool call share an id
- **GIVEN** the agent calls `shell` at step 4
- **WHEN** the call fails
- **THEN** its TOOL_START and TOOL_FAILED records carry the same `call_id` and `step = 4`

### Requirement: Records carry their step number

Every record emitted on the run's thread during a ReAct step MUST carry that step's `step` number; records emitted on threads without a bound call (for example the MCP event loop thread) MAY lack `call_id` and `step`.

Feature: Structured event logging

#### Scenario: Records inside a step carry its number
- **GIVEN** a run is executing step 3 on its own thread
- **WHEN** a component logs a WARNING on that thread during the step
- **THEN** the stored record carries `step = 3`

#### Scenario: Records on an unbound thread may lack the step
- **GIVEN** the MCP event loop thread logs a record while the run is at step 3
- **WHEN** that record is written
- **THEN** it may lack `step` and `call_id`

### Requirement: Child runs point at their launching call

A sub-agent run, a plan-step run and a diagnostic run MUST carry, as `parent_call_id`, the `call_id` of the tool call (including the `plan` call) that launched it; a plan-step or diagnostic run MUST also carry `plan_step` (the plan step id) on its RUN_BEGIN.

Feature: Structured event logging

#### Scenario: Sub-agent run points at its spawning call
- **GIVEN** the main agent calls `spawn_agent` with `call_id = "c1"`
- **WHEN** the sub-agent run starts on a pool thread
- **THEN** its RUN_BEGIN record carries `parent_call_id = "c1"`
- **AND** its own tool and LLM records carry their own `call_id` values, not `c1`

#### Scenario: Plan call is counted like a tool call
- **GIVEN** a run executes one `shell` call and one plan whose outcome is unsuccessful
- **WHEN** the run ends
- **THEN** the plan call is closed by a TOOL_FAILED record with `tool = "plan"`
- **AND** RUN_END carries `tool_calls = 2` and `tool_failures = 1`

#### Scenario: Plan steps point at the plan call
- **GIVEN** the agent executes a plan, recorded as a tool call `tool = "plan"` with `call_id = "p1"`
- **WHEN** plan step `fetch` starts its sub-agent run
- **THEN** that run's RUN_BEGIN carries `parent_call_id = "p1"` and `plan_step = "fetch"`

### Requirement: Deferred calls close with their original identity

A deferred call completed after operator confirmation or cancelled MUST close with the `call_id`, `step` and run identity of its TOOL_START.

Feature: Structured event logging

#### Scenario: Confirmed call closes with its original id
- **GIVEN** a `file_write` call at step 2 with `call_id = "w1"` is deferred for operator confirmation
- **WHEN** the operator approves it and the write completes on another thread
- **THEN** the TOOL_END record carries `call_id = "w1"`, `step = 2` and the original run's `trace` and `agent`

#### Scenario: Cancelled call closes with its original id
- **GIVEN** a `file_write` call at step 2 with `call_id = "w1"` was deferred for operator confirmation 2.5 seconds ago
- **WHEN** the operator cancels it
- **THEN** one TOOL_END record carries `call_id = "w1"`, `step = 2`, `cancelled = true`, `exit_code = -1` and `dur_ms = 2500`

### Requirement: Startup is bracketed by process lifecycle events

The application MUST emit `BOOT_BEGIN` immediately after logging is configured, carrying the agent name as `agent_name`, and `BOOT_END` once startup is complete, carrying `dur_ms` since `BOOT_BEGIN` and the counts `warnings` and `errors` of WARNING and ERROR/CRITICAL records emitted during startup. When startup is complete is defined once, by the `startup-warning-digest` requirement "Startup collection has a fixed window".

Feature: Structured event logging

#### Scenario: Startup with one warning
- **GIVEN** startup logs exactly one WARNING (a model catalog refresh failure) and no errors
- **WHEN** startup completes
- **THEN** one `BOOT_BEGIN` and one `BOOT_END` record with the same `boot_id` are stored
- **AND** `BOOT_END` carries `warnings = 1`, `errors = 0` and a non-negative `dur_ms`

#### Scenario: Startup begins with the agent name
- **GIVEN** an agent named `pie`
- **WHEN** logging has been configured at startup
- **THEN** exactly one `BOOT_BEGIN` record with `agent_name = "pie"` is stored for the new `boot_id`

#### Scenario: Last startup is selectable
- **GIVEN** the store holds records from several process starts
- **WHEN** a reader selects the `boot_id` of the most recent `BOOT_BEGIN`
- **THEN** every startup warning of that process is selectable by that `boot_id`

### Requirement: Startup end level reflects errors

`BOOT_END` MUST be emitted at WARNING level when `errors` is greater than zero and at INFO level otherwise.

Feature: Structured event logging

#### Scenario: Startup with an error ends at warning level
- **GIVEN** startup logs one ERROR and no warnings
- **WHEN** startup completes
- **THEN** `BOOT_END` is stored at WARNING level with `warnings = 0` and `errors = 1`

### Requirement: Tool and LLM records are self-contained

Each tool record MUST carry `tool` and, for MCP tools, `server`; TOOL_START, TOOL_END and TOOL_FAILED MUST carry `args`, a compact summary of the call's arguments built from masked arguments. `LLM_CALL`, `LLM_END` and `LLM_FAILED` MUST carry `model` and `provider`. Records produced by `secret_get` carry only the key name in `args`.

Feature: Structured event logging
Rule: One record answers "what was called, with what, how long it took and how it ended" without a second lookup.

#### Scenario: Failed MCP tool record explains itself
- **GIVEN** the MCP tool `agent_browser_open` on server `agent-browser` times out after 15000 ms
- **WHEN** the failure is logged
- **THEN** the TOOL_FAILED record carries `tool = "agent_browser_open"`, `server = "agent-browser"`, `args` with the requested URL, `dur_ms`, `error_type` and the timeout message in `err`

### Requirement: Closing tool records carry duration and outcome

TOOL_END MUST carry `dur_ms` and `exit_code`. A cancelled deferred call's TOOL_END MUST carry `cancelled = true`, `exit_code = -1` and `dur_ms` measured from deferral to cancellation. TOOL_FAILED MUST carry `dur_ms`, `exit_code`, `error_type`, a non-empty `err`, and `http_status` when known.

Feature: Structured event logging

#### Scenario: Failure without error text still explains itself
- **GIVEN** a `shell` call fails with exit code 2, an empty error field and stderr output `permission denied`
- **WHEN** the failure is logged
- **THEN** the TOOL_FAILED record's `err` contains `permission denied`

#### Scenario: Failure without any text names the exit code
- **GIVEN** a tool call fails with exit code 3 and produces no error text and no output
- **WHEN** the failure is logged
- **THEN** the TOOL_FAILED record's `err` is `exit_code=3; no error text`

### Requirement: Free-text fields are capped after masking

After masking, `msg`, `args` and `goal` MUST be capped at 8,000 characters and `err` at 65,536 characters; a capped value MUST end with a marker stating how many characters were removed. Emitters MUST NOT truncate a field before it reaches the masking step.

Feature: Structured event logging

#### Scenario: A huge error text is capped
- **GIVEN** a TOOL_FAILED record whose `err` is 100,000 characters long
- **WHEN** the record is written
- **THEN** the stored `err` holds the first 65,536 characters followed by `…[+34464 chars]`

#### Scenario: A normal stack trace is kept whole
- **GIVEN** a TOOL_FAILED record whose `err` is a 12,000-character stack trace
- **WHEN** the record is written
- **THEN** the stored `err` equals the full stack trace

### Requirement: Routine and duplicate records are not stored

The application MUST NOT emit prose records that duplicate a run lifecycle event: the sub-agent `Starting (model: …)` and `Done in …` records and the supervisor's `spawn_agent: … done` record. The supervisor's failure and cancellation records MUST be kept and carry `error_type` and `err`. The scheduler's `Running scheduled job …` record MUST be kept and carry `job` and `job_run_id`.

Feature: Structured event logging

#### Scenario: A completed sub-agent run is recorded once
- **GIVEN** a sub-agent run completes successfully
- **WHEN** its records are stored
- **THEN** the run's completion appears only as its RUN_END record
- **AND** no `Done in` or `spawn_agent: … done` record is stored

#### Scenario: Scheduled job launch keeps its record
- **GIVEN** the scheduled job `nightly` launches with run id `run-1f2e`
- **WHEN** the launch is logged
- **THEN** a `Running scheduled job` record carries `job = "nightly"` and `job_run_id = "run-1f2e"`

### Requirement: Noisy routine records are suppressed

The MCP OAuth "tokens written to disk" record MUST be emitted at DEBUG without the scope list. The context-size compaction warning MUST be emitted at most once per run. The loggers `httpcore` and `mcp.client` MUST be limited to WARNING and above, in addition to the existing `httpx`, `telegram` and `telegram.ext`.

Feature: Structured event logging

#### Scenario: Compaction warning once per run
- **GIVEN** a run whose context stays above the compaction threshold for 10 steps
- **WHEN** the run completes
- **THEN** exactly one context-size compaction warning is stored for that run

#### Scenario: OAuth token persistence is not stored at INFO
- **GIVEN** the MCP OAuth flow writes tokens with scopes `read write` to disk
- **WHEN** logging runs at the default INFO level
- **THEN** no record about the token write is stored
- **AND** at DEBUG level the record contains no scope list

#### Scenario: MCP transport chatter is not stored
- **GIVEN** the MCP client logs an INFO record about a negotiated protocol version
- **WHEN** logging is configured
- **THEN** the record is not stored

### Requirement: Every record carries process identity

Process identity — a `boot_id` generated once per process start and the process `pid` — MUST be present on every record emitted by the process, on every thread, including records emitted outside any run.

Feature: Structured event logging
Rule: Process identity is constant for the process and is added by the processor chain rather than by context-local state, so worker threads carry it without explicit binding.

#### Scenario: Worker-thread records carry process identity
- **GIVEN** a record emitted on a thread that never called `bind_run_context` (e.g. the MCP event loop thread)
- **WHEN** the record is written
- **THEN** it carries the same `boot_id` and `pid` as records from the main thread

#### Scenario: A restart produces a new boot id
- **GIVEN** the application is stopped and started again
- **WHEN** records are written after the restart
- **THEN** they carry a `boot_id` different from every record written before the restart

### Requirement: Prompt id is bound at run start

The prompt id MUST be bound into the structlog context at `run()` start via `bind_run_context()`, alongside the existing trace/agent/run-label, and MUST be inherited by sub-agents via the existing context propagation.

Feature: Structured event logging

#### Scenario: Run start binds the prompt id
- **GIVEN** a run for prompt #7 starts
- **WHEN** its RUN_BEGIN record is written
- **THEN** that record carries `prompt_id = 7`

### Requirement: Each lifecycle moment is recorded once

Each lifecycle moment MUST be recorded by exactly one structured event — the `log_event` record is the record of truth — and that event MUST carry the operational fields previously held by any duplicate prose line. Each completed LLM request MUST be closed by exactly one `LLM_END` (success) or `LLM_FAILED` (failure) record.

Feature: Structured event logging
Rule: Duplicate prose records that restate a structured event for the same lifecycle moment are removed, not kept in parallel.

#### Scenario: LLM success is recorded exactly once
- **GIVEN** an LLM chat request succeeds
- **WHEN** the reply is returned
- **THEN** exactly one `LLM_END` record is emitted carrying `model`, `provider` and `dur_ms`
- **AND** it carries `tokens_in`, `tokens_out` and `finish_reason` when the provider reported them

#### Scenario: Interrupted LLM request gets no closing record
- **GIVEN** an LLM request is interrupted by a `BaseException` that is not an `Exception`, such as task cancellation
- **WHEN** the request ends
- **THEN** it is not a completed request as defined by "LLM failure records carry a fixed category" and gets neither `LLM_END` nor `LLM_FAILED`

### Requirement: LLM failure records carry a fixed category

An LLM request is completed when its reply is returned or its provider call raises an `Exception`. Its `LLM_FAILED` MUST carry a fixed, non-sensitive `err` category (`cancelled` for a client or provider cancellation error), never provider text. An unclassified `Exception` is recorded as `unexpected_error` and the same exception object MUST propagate. A `BaseException` that is not an `Exception` MUST produce no closing record and MUST propagate unchanged.

Feature: Structured event logging

#### Scenario: Unexpected adapter exception closes the request once
- **GIVEN** a provider adapter raises an unclassified `RuntimeError` whose message contains provider text
- **WHEN** no cancellation is requested
- **THEN** exactly one `LLM_FAILED` carries `error_type = "RuntimeError"` and `err = "unexpected_error"` and no provider text
- **AND** the same `RuntimeError` object reaches the caller

#### Scenario: Client or provider cancellation is recorded by category
- **GIVEN** the client or provider raises the client's cancellation error during the request
- **WHEN** the request ends
- **THEN** exactly one ERROR `LLM_FAILED` carries `err = "cancelled"` and the cancellation reaches the caller

### Requirement: LLM failures racing a cancellation are not recorded

When a cancellation is requested and the request raises an `Exception` other than the cancellation error, no `LLM_FAILED` MUST be recorded. A classified failure MUST be converted into the client's cancellation error; an unclassified exception MUST propagate as the same exception object.

Feature: Structured event logging

#### Scenario: Classified failure racing a cancellation is converted
- **GIVEN** a cancellation is requested while the provider reply is an HTTP 503 failure
- **WHEN** the request ends
- **THEN** the caller receives the client's cancellation error and no `LLM_FAILED` record is stored

#### Scenario: Unexpected exception racing a cancellation is unchanged
- **GIVEN** a cancellation is requested while the provider adapter raises an unclassified `RuntimeError`
- **WHEN** the request ends
- **THEN** the same `RuntimeError` object reaches the caller and no `LLM_FAILED` record is stored

### Requirement: Unexpected tool exceptions close their span once

An unexpected tool exception MUST close its lifecycle span with a single `TOOL_FAILED` record; a separate `ERROR` record for the same failure MUST NOT be emitted.

Feature: Structured event logging

#### Scenario: Unexpected MCP tool exception closes its span once
- **GIVEN** an MCP tool call raises an unexpected exception
- **WHEN** the loop handles the exception
- **THEN** exactly one `TOOL_FAILED` record carries the `call_id` of its TOOL_START, `error_type` and `err`
- **AND** no additional `ERROR`-type record is emitted for the same failure

### Requirement: Event vocabulary has thirteen members

The `LogEvent` enumeration MUST stay closed at its thirteen core members (TOOL_START, TOOL_END, TOOL_FAILED, LLM_CALL, LLM_END, LLM_FAILED, STEP_BEGIN, STEP_END, RUN_BEGIN, RUN_END, BOOT_BEGIN, BOOT_END, ERROR); optional background components do not extend it. `ERROR` remains a reserved member — no call site emits it; it stays a valid (zero-match) `event_type` filter value for future error paths. `STEP_BEGIN`/`STEP_END` are emitted at DEBUG level.

Feature: Structured event logging

#### Scenario: Enumeration holds exactly the thirteen members
- **GIVEN** the `LogEvent` enumeration
- **WHEN** its members are listed
- **THEN** they are exactly the thirteen core members, including `LLM_END`, `BOOT_BEGIN` and `BOOT_END`

### Requirement: Masking set covers every secret source

The masking set MUST be built at startup from the `[secrets]` vault values (including a legacy flat vault), the resolved values of configuration fields declared as credentials, and every value of MCP server `env` and `headers` maps, and MUST be extended at run time with every secret registered by the application (OAuth access and refresh tokens).

Feature: Structured event logging

#### Scenario: A plain vault value is not masked
- **GIVEN** the vault contains `[values]` with `JIRA_USER = "admin-user"`
- **AND** a log record whose `msg` contains `admin-user`
- **WHEN** the record is written
- **THEN** the stored `msg` still contains `admin-user`

#### Scenario: A declared config credential is masked
- **GIVEN** a provider `api_key` resolved from `env:OPENAI_KEY` to `sk-live-123456`
- **AND** a log record whose `err` contains `sk-live-123456`
- **WHEN** the record is written
- **THEN** the stored `err` does not contain `sk-live-123456`

#### Scenario: A runtime OAuth token is masked
- **GIVEN** the MCP OAuth flow obtained the access token `ya29.token-value` after startup
- **WHEN** a later record contains `ya29.token-value`
- **THEN** the stored record does not contain `ya29.token-value`

#### Scenario: MCP header value is masked
- **GIVEN** an MCP server configured with header `Authorization = "Bearer abcdef123"`
- **WHEN** a record containing `Bearer abcdef123` is written
- **THEN** the stored record does not contain `abcdef123`

### Requirement: Masking applies to free-text fields before truncation

Masking MUST apply to free-text fields only (`msg`, `err`, `args`, `goal` and any other string field that is not a generated field). Masking MUST happen before any truncation of a field.

Feature: Structured event logging

#### Scenario: Masking happens before truncation
- **GIVEN** a tool argument whose value is 80 characters long and contains a secret at characters 55–75
- **WHEN** the tool's TOOL_START record is written with its argument summary
- **THEN** the stored `args` contains the masking placeholder and no prefix of the secret

### Requirement: Generated log fields are never masked

Masking MUST NOT alter the generated fields `ts`, `level`, `logger`, `agent`, `trace`, `prompt_id`, `event_type`, `boot_id`, `pid`, `call_id`, `parent_call_id`, `step`, `tool`, `server`, `model`, `provider`, `error_type`, `outcome`, `introspection`, `dur_ms`, `exit_code`, `http_status`, `tokens_in`, `tokens_out`, `job`, `job_run_id`.

Feature: Structured event logging

#### Scenario: Generated fields are never altered
- **GIVEN** a `[secrets]` value that happens to equal a substring of a trace id or call id
- **WHEN** a record carrying that trace id and call id is written
- **THEN** `trace` and `call_id` are stored unchanged

### Requirement: Short secrets are masked only outside log records

Log records MUST mask only values of the masking set that have at least six characters; shell output and the read-time masking of the log tools MUST mask every non-empty value of the set.

Feature: Structured event logging

#### Scenario: Short values are not masked in log records
- **GIVEN** the vault contains `[secrets]` with `PIN = "1234"`
- **WHEN** a record containing `1234` is written
- **THEN** the stored record still contains `1234`
- **AND** a startup warning named `PIN` as not masked

#### Scenario: Short secrets are masked in shell output
- **GIVEN** the vault contains `[secrets]` with `PIN = "1234"`
- **WHEN** a `shell` call prints `pin=1234`
- **THEN** the output returned to the agent and its shell output artifact contain the masking placeholder instead of `1234`

### Requirement: Credential configuration fields are declared

A configuration field that holds a credential MUST be declared as one; a test fails when a field whose name looks like a credential is neither declared nor explicitly allowlisted.

Feature: Structured event logging

#### Scenario: Undeclared credential field fails the check
- **GIVEN** a configuration dataclass gains a field named `webhook_token` that is neither declared as a credential nor allowlisted
- **WHEN** the test suite runs
- **THEN** the credential-declaration test fails naming `webhook_token`
