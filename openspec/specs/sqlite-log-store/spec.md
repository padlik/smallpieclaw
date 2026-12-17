# SQLite Log Store Specification

## Purpose

Define the storage mechanics of the structured log primary sink: a SQLite WAL database (`agent_logs.sqlite`) with wide-column rows, single-writer queue ingestion, time-based retention, and graceful degradation to prose-only operation. Query behavior over the store is defined by the `runtime-log-introspection` capability; the structured-stream contract it serves is defined by `structured-event-logging`.

## Requirements

### Requirement: SQLite WAL store as the structured log sink

The application MUST store every structured log record as a row in a SQLite database at `~/.local/state/<agent_name>/logs/agent_logs.sqlite`, configured with WAL journal mode.

Feature: sqlite-log-store
Rule: The structlog processor chain, closed `LogEvent` taxonomy, contextvars run identity, and secret redaction are governed by `structured-event-logging` — this capability governs only storage mechanics.

#### Scenario: A structured record is stored as a row
- **GIVEN** the logging system is configured
- **WHEN** any component not subject to component log isolation emits a log record
- **THEN** a row is inserted into `agent_logs.sqlite` containing every wide-column field the record carries in its column
- **AND** all remaining fields of the record are preserved in the row's `extra` JSON
- **AND** the row's `search_text` equals the casefolded compact-JSON serialization of the full record

#### Scenario: Level names are stored lowercase
- **GIVEN** structlog emits level names in lowercase
- **WHEN** a record is stored
- **THEN** the `level` column holds the lowercase name (e.g. `warning`, not `WARNING`)

#### Scenario: Committed records survive process kill
- **GIVEN** records have been committed to the store
- **WHEN** the process is killed with SIGKILL and restarted
- **THEN** all committed records are readable after WAL replay
- **AND** the loss is bounded to records still in the in-memory queue at kill time

### Requirement: Indexed lookups across full retention

The store MUST provide indexed lookups on `ts`, `trace`, `prompt_id`, `agent`, `boot_id` and `call_id`, plus partial indexes on `event_type`, `tool` and `error_type` (rows where the column is not NULL), so trace-, prompt-, process-, call-, tool-, error- and time-scoped queries resolve as index seeks over the full retention window rather than linear scans.

Feature: sqlite-log-store

#### Scenario: Prompt-scoped query reaches a record from a previous day
- **GIVEN** a record with `prompt_id = "01JARYN6R0"` was stored three days ago
- **WHEN** the store is queried with `prompt_id = "01JARYN6R0"`
- **THEN** the record is returned via the `prompt_id` index

#### Scenario: Trace-scoped query reaches a scheduled job's old trace
- **GIVEN** a scheduled job ran two days ago under trace `r-9f3c` and its records are in the store
- **WHEN** the store is queried with `trace = "r-9f3c"`
- **THEN** the job's records are returned via the `trace` index

#### Scenario: Call-scoped query pairs a call's records
- **GIVEN** a tool call with `call_id = "a1b2c3d4e5f6"` produced a TOOL_START and a TOOL_FAILED record
- **WHEN** the store is queried with `call_id = "a1b2c3d4e5f6"`
- **THEN** both records are returned via the `call_id` index

#### Scenario: Process-scoped query returns one startup
- **GIVEN** records from two process starts are stored
- **WHEN** the store is queried with the `boot_id` of the later start
- **THEN** only that process's records are returned via the `boot_id` index

### Requirement: Single-writer queue ingestion

All structured records MUST flow through a bounded in-memory queue (`SQLiteQueueHandler` → bounded `queue.Queue` → `SqliteLogWriter` daemon thread) to one writer thread that owns the only database connection and performs batched INSERTs. The emitting hot path MUST never block on database I/O. On graceful shutdown the queue MUST be drained before exit.

Feature: sqlite-log-store
Rule: The queue is bounded; when full, the oldest records are dropped, a dropped counter increments, and a WARNING is emitted to the prose sink.

#### Scenario: Concurrent emitters are serialized
- **GIVEN** the react loop, a sub-agent pool thread, and a scheduler job emit records concurrently
- **WHEN** the records are ingested
- **THEN** every record is stored exactly once with no locking error surfaced to any emitter

#### Scenario: Hot path does not block on database I/O
- **GIVEN** the writer thread is mid-INSERT
- **WHEN** the react loop emits another record
- **THEN** the emit call returns immediately after enqueueing

#### Scenario: Queue overflow drops oldest rather than blocking
- **GIVEN** the bounded queue is full
- **WHEN** additional records are emitted
- **THEN** the oldest queued records are dropped
- **AND** a WARNING documenting the drop count is emitted to the prose sink
- **AND** the emitting thread is never blocked

#### Scenario: Graceful shutdown drains the queue
- **GIVEN** records are pending in the queue at shutdown
- **WHEN** the agent stops gracefully
- **THEN** all queued records are committed before process exit

### Requirement: Time-based retention

The store MUST delete rows older than the retention horizon (30 days) via a time-cutoff DELETE, executed at startup and daily, followed by a WAL checkpoint. This replaces gzip rotation for the structured stream.

Feature: sqlite-log-store

#### Scenario: Rows older than the retention horizon are deleted
- **GIVEN** the store contains rows 31 days old and rows from today
- **WHEN** the retention task runs
- **THEN** the 31-day-old rows are deleted
- **AND** recent rows are preserved

### Requirement: Graceful degradation when the store is unavailable

If the database cannot be opened or a write fails persistently, the agent MUST continue operating with the prose sink only: the structured sink is disabled, a WARNING is emitted to the prose sink, and the react loop never depends on store availability.

Feature: sqlite-log-store

#### Scenario: Unwritable store degrades to prose-only operation
- **GIVEN** the logs directory is read-only so `agent_logs.sqlite` cannot be created
- **WHEN** the agent starts
- **THEN** the agent starts and runs normally
- **AND** prose records continue to be written to `agent.log`
- **AND** a WARNING documents that the structured store is disabled

#### Scenario: log_query fails gracefully when the store is unavailable
- **GIVEN** the structured store is disabled
- **WHEN** the agent invokes `log_query`
- **THEN** a well-formed error or empty result is returned rather than a crash

### Requirement: Existing stores gain new columns in place

When the application opens an existing store whose `events` table lacks any of the columns defined by this capability, it MUST add each missing column with `ALTER TABLE … ADD COLUMN` and create the missing indexes, without rewriting or deleting existing rows. Existing rows MUST keep NULL in the new columns, except `introspection`, which MUST read `0`.

Feature: sqlite-log-store
Rule: Old rows are not migrated; they remain readable with their original fields in `extra`.

#### Scenario: Store created by an earlier release is upgraded
- **GIVEN** an `agent_logs.sqlite` created by an earlier release with only the original columns and 1,000 rows
- **WHEN** the application starts and opens the store
- **THEN** the `events` table contains every column and index defined by this capability
- **AND** the 1,000 rows are still present with unchanged `extra`, NULL in the new columns and `introspection = 0`
- **AND** new records are written with their new columns populated

#### Scenario: Upgrade is idempotent
- **GIVEN** a store that already has every column and index
- **WHEN** the application opens it again
- **THEN** no schema change is made and no error is raised

### Requirement: Records map to wide columns

Each record MUST be mapped to wide columns — `ts`, `level`, `logger`, `agent`, `trace`, `prompt_id`, `event_type`, `msg`, the correlation columns `boot_id`, `call_id`, `parent_call_id`, `step`, the classification columns `tool`, `server`, `model`, `provider`, `error_type`, `outcome`, `introspection`, and the measure columns `dur_ms`, `exit_code`, `http_status`, `tokens_in`, `tokens_out`. A record key `exit` (legacy spelling) MUST be stored in `exit_code`.

Feature: sqlite-log-store

#### Scenario: Tool failure fields land in columns
- **GIVEN** a record with `event_type = "TOOL_FAILED"`, `tool = "shell"`, `call_id = "a1b2c3d4e5f6"`, `step = 3`, `dur_ms = 120`, `exit_code = 2`, `error_type = "tool_error"` and `err = "boom"`
- **WHEN** the record is stored
- **THEN** `tool`, `call_id`, `step`, `dur_ms`, `exit_code` and `error_type` are stored in their columns
- **AND** `err` is stored in `extra`
- **AND** `extra` does not repeat any column value

#### Scenario: Legacy exit key is stored as exit_code
- **GIVEN** a record carrying `exit = 1` (for example imported by the backfill CLI)
- **WHEN** the record is stored
- **THEN** the row's `exit_code` column is `1`

### Requirement: Remaining fields are kept in extra and search_text

All remaining operational fields (`args`, `err`, `goal`, `finish_reason`, `pid`, `plan_step`, `job`, `job_run_id`, `label`, run counters, module-specific keys, …) MUST be stored in an `extra` JSON column, and each row MUST carry a `search_text` column holding the casefolded compact-JSON serialization of the full record.

Feature: sqlite-log-store
Rule: The store is the machine-readable primary sink; the prose `agent.log` remains the human surface.

#### Scenario: A structured record is stored as a row
- **GIVEN** the logging system is configured
- **WHEN** any component not subject to component log isolation emits a log record
- **THEN** a row is inserted into `agent_logs.sqlite` containing every wide-column field the record carries in its column
- **AND** all remaining fields of the record are preserved in the row's `extra` JSON
- **AND** the row's `search_text` equals the casefolded compact-JSON serialization of the full record

### Requirement: Typed columns hold only typed values

Integer columns (`step`, `dur_ms`, `exit_code`, `http_status`, `tokens_in`, `tokens_out`) MUST receive only integer values; a non-integer value for one of those keys MUST stay in `extra`. `introspection` MUST hold `1` for records marked as introspection and `0` otherwise.

Feature: sqlite-log-store

#### Scenario: Non-integer measure stays in extra
- **GIVEN** a record carrying `dur_ms = "fast"`
- **WHEN** the record is stored
- **THEN** the row's `dur_ms` column is NULL
- **AND** `extra` contains `"dur_ms": "fast"`
