# AGENTS.md — OpenCode Instructions for smallpieclaw

## CRITICAL: Skill loading

**Before invoking ANY OpenSpec stage or /opsx command, you MUST load TWO skills:**

1. Load `openspec-workflow` — the standard workflow framework
2. Load the stage-specific skill (e.g. `openspec-apply-change`, `openspec-propose`, etc.)

**Concrete triggers — load both skills when you see:**
- User says `/opsx-apply`, `/opsx-propose`, `/opsx-verify`, `/opsx-archive`, `/opsx-explore`, `/opsx-sync`
- User says "implement tasks from an OpenSpec change", "apply this change", "propose a change", etc.
- You are about to run `openspec instructions apply`, `openspec status`, `openspec list`, etc.
- You are reading files under `openspec/changes/<name>/`

Failure to load `openspec-workflow` will result in missing critical workflow context.


## OpenSpec Artifact Search

Use QMD as the primary discovery and search interface for OpenSpec artifacts.

### Search policy

- For semantic or cross-artifact searches within `openspec/`, use QMD first.
- Scope QMD searches to the `openspec` collection.
- Use QMD to discover relevant requirements, scenarios, proposals, designs, and tasks.
- After locating an artifact, use `Read` to inspect the authoritative file before making changes or drawing compliance conclusions.
- Use `Grep` and `Glob` when exact matches, complete enumeration, or filesystem discovery are required.
- If QMD is unavailable, stale, or returns insufficient results, fall back to `Grep`, `Glob`, and `Read`.
- Never treat absence from QMD results as proof that an OpenSpec artifact does not exist.

### Important constraints

- OpenSpec Markdown files remain the source of truth.
- QMD is a retrieval index, not an authoritative specification database.
- Do not modify specifications or generate relationships solely from QMD search snippets.
- When validating specification completeness or traceability, inspect all relevant source artifacts.
- Do not assume QMD knows which OpenSpec change artifacts are active, archived, or superseded.


## Reasoning

- Prefer retrieval-led reasoning over relying on pretrained knowledge.
- Inspect the existing codebase, configuration, documentation, tests, and relevant skills before making assumptions.
- Reuse existing patterns, utilities, abstractions, and conventions unless there is a concrete reason to introduce something new.
- For unfamiliar APIs, libraries, frameworks, or project-specific behavior, verify against authoritative documentation or the repository before implementing.
- Distinguish clearly between facts verified from the repository, facts retrieved from external documentation, and assumptions.
- Do not invent APIs, configuration options, files, commands, or project conventions.
- Before implementing a non-trivial change, identify affected components, dependencies, interfaces, tests, documentation, and configuration.
- Prefer the smallest correct change that satisfies the requirement. Avoid unrelated refactoring.



## Code quality

- Follow the existing project architecture and conventions.
- Avoid unnecessary superclasses, deep inheritance hierarchies, and large files.
- Prefer small, cohesive modules and functions with clear responsibilities.
- Follow PEP 8 and the project’s established formatting/linting conventions.
- Include type hints for all function parameters and return types.
- Write docstrings for all public modules, classes, functions, and methods.
- Prefer explicit, readable code over clever or overly abstract implementations.
- Avoid premature abstractions. Introduce an abstraction only when it provides a clear maintainability or reuse benefit.
- Preserve backward compatibility unless the requested change explicitly requires breaking it.
- Handle errors explicitly and preserve useful error context.
- Do not silently swallow exceptions or introduce broad exception handling without justification.
- Keep configuration, secrets, environment-specific values, and business logic properly separated.
- Do not introduce dependencies when the existing standard library or project dependencies are sufficient.


## Verification

- **Review and test execution are separate.** Panel reviewers (including the judge) and OpenSpec reviewers inspect diffs, source, tests, and existing reports only. Do not execute tests, builds, or fixtures, even in a read-only review. If evidence is missing, give the orchestrator the exact check needed. The orchestrator assigns one validation runner with explicit command scope and uses read-only reviewer permissions when available.
- **No-VM validation uses an explicit allowlist of test files.** Do not run broad selections such as `pytest tests` or `make test`: pytest can invoke the Lima fixture without an explicit VM command. Running VM-backed tests requires explicit approval for that validation run and its fixture side effects. Report and exclude evidence from any run that exceeds its authorization.

- After every code change, run:
    - ruff check .
    - vulture . vulture_whitelist.py --min-confidence 80
- Run the most relevant tests after each meaningful implementation step.
- Before declaring a task complete, run the complete applicable test suite and all required static checks.
- If a check fails:
    1. Investigate the root cause.
    2. Fix the issue.
    3. Re-run the failed check.
    4. Do not declare the task complete while required checks remain failing.
- Do not weaken, disable, suppress, or modify lint/test rules merely to make verification pass unless explicitly requested.
- When tests are missing for new behavior, add appropriate tests unless there is a documented reason not to.
- Verify both the changed behavior and relevant regression scenarios.


## Development discipline 

- Never work directly on the main branch.
-  Before modifying code, inspect the current Git state, branch, and any existing changes.
- For a single-agent, isolated modification, use a dedicated feature/* or fix/* branch.
- For multi-agent or parallel development, use a separate Git worktree/workspace for each independent task. Never allow parallel agents to modify the same working tree.
- Prefer worktrees whenever the scope or impact of parallel changes is uncertain. Changes that appear independent may affect the same code, tests, fixtures, configuration, or integration points and can therefore cause conflicts.
- Keep each worktree focused on one well-defined task and avoid sharing uncommitted changes between worktrees.
- Delegate independent, well-defined tasks to sub-agents when this improves correctness or efficiency.
- When delegating work, clearly define the task scope, constraints, and expected output.
- Review sub-agent results before incorporating them into the primary implementation.
- Before merging parallel work, run the relevant tests and resolve any conflicts or behavioural interactions between the changes.

## Git

- Do not commit or merge changes without explicit user approval or a direct command.
- Do not rewrite Git history unless explicitly instructed.
- Do not force-push unless explicitly instructed.
- Keep commits focused when the user has requested commits.
- Do not include unrelated changes in the requested work.
- Before committing, inspect the diff and verify that only intended changes are included.

## OpenSpec

- When using OpenSpec, follow its defined workflow strictly and in order.
- Do not skip, reorder, or implicitly advance OpenSpec steps.
- Do not move to the next OpenSpec step without an explicit user command.
- For propose, apply, verify, and archive workflows, use the local openspec-git-discipline skill.
- Follow the skill’s proposal-commit-before-apply and merge-before-archive requirements exactly.
- Do not perform OpenSpec archive/merge operations without the required user approval and workflow state.

## Tools and environment

- Do not install tools, packages, programs, scripts, plugins, or dependencies without explicit user approval or a direct command.
- Do not modify global system configuration without explicit approval.
- Do not mount filesystems without explicit user approval.
- Do not make destructive operations unless explicitly authorized.

## Documentation

- When a feature changes user-visible behavior, update the relevant README/documentation as part of the implementation.
- Update configuration examples when configuration changes.
- Update usage examples when CLI/API behavior changes.
- Update architecture/developer documentation when the implementation changes an architectural contract.
- Do not add documentation that merely repeats obvious implementation details.
- Documentation must describe the actual implemented behavior, not intended or hypothetical behavior.

## Usability

- Consider usability for every user-facing change.
-  Check error messages, CLI/API ergonomics, defaults, discoverability, and failure behavior.
-  Prefer actionable error messages that explain what went wrong and, where possible, how to fix it.
-  Preserve existing user workflows unless a change intentionally modifies them.
-  When adding a feature, consider:
    - configuration ergonomics;
    - sensible defaults;
    - backward compatibility;
    - clear error handling;
    - help/usage output;
    - examples;
    - logging/observability;
    - migration requirements;
    - accessibility where applicable.
- Do not add unnecessary UX complexity merely to expose internal implementation details.

## Dev Commands

```bash
make test       # pytest tests/ -v --tb=short
make lint       # ruff check . && vulture . vulture_whitelist.py --min-confidence 80 --exclude interfaces.py
make check      # lint + test (run this before committing)
make install-dev  # pip install -r requirements-dev.txt
```

Run a single test file: `pytest tests/test_react_loop.py -v`
Run a single test: `pytest tests/test_react_loop.py::TestExtractJsonCandidates::test_single_object -v`

## Architecture

**Composition root:** `main.py` constructs all objects and wires dependencies explicitly. No DI container or service locator.

**ReAct loop:** Extracted from `agent_controller.py` into standalone `react_loop.py`. The loop receives a `ReactContext` dataclass with all deps and mutable state. `agent_controller.py` is now a thin orchestrator that builds the context and delegates to `react_loop()`.

**Protocols:** `interfaces.py` defines `Protocol` classes (`LLMProvider`, `ToolBackend`, `MemoryBackend`, etc.) for structural typing. Existing classes conform without explicit inheritance. Used for type-safe DI and test mocking.

**Config:** `config_schema.py` provides typed dataclasses (`AppConfig`, `AgentConfig`, `ModelConfig`, etc.) via `parse_config()`. Migration from raw `cfg` dict to typed config is **incremental** — both forms coexist. `env:VAR` references in string values are whole-string only (no inline interpolation). Missing env vars cause startup errors.

**Exception hierarchy:** `exceptions.py` — `AgentError` → `LLMError`, `ToolError`, `MCPError`, `ConfigError`, `SecurityError`. Use specific exceptions; broad `except Exception` is tolerated for daemon resilience but narrowing is the goal.

**Built-in tools package:** `builtin_executor.py` is now a dispatcher/facade that imports from the `builtin_tools/` subpackage. Tool logic lives in submodules (`shell.py`, `files.py`, `memory.py`, `agents.py`, `schedule.py`, `context_io.py`, etc.); `descriptors.py` owns the `BUILTIN_TOOLS` registry. `builtin_executor.py` retains confirmation-token management and error-classification contract.

**Agent runtime (ADR-0007):** `agent_runtime.py` introduces `RuntimeProfile` (ON_DEMAND_SUBAGENT, SCHEDULED_AGENT, PLAN_STEP_AGENT, DIAGNOSTIC_AGENT) as a construction-time policy enum for sub-agents. `MAIN` construction stays in `main.py`; `AgentRuntime.create` builds `SubAgentRunner` products.

**Sub-agent supervision:** `sub_agent_supervisor.py` centralizes sub-agent lifecycle (admission, execution, cleanup, callbacks) via `SubAgentSupervisor`. Replaces ad-hoc supervision in `agent_controller.py`. Uses `SupervisionOptions` and `SubmissionRequest` dataclasses.

## Key Modules

| Module | Role |
|---|---|
| `llm_client.py` | Multi-provider LLM (openai, incl. OpenAI-compatible services via `base_url`; google, anthropic, ollama) + embeddings |
| `builtin_executor.py` | Dispatcher/facade for built-in tools; confirmation-token management and error-classification contract; imports from `builtin_tools/` |
| `builtin_tools/` | Built-in tool subpackage: `shell.py`, `files.py`, `memory.py`, `agents.py`, `schedule.py`, `context_io.py`, `descriptors.py` (registry), `schemas.py`, `patterns.py`, `logquery_helpers.py`, `secrets_log.py`, `text_utils.py`, `skills.py` (`skill_load` dispatch, full load, activation header) |
| `agent_logging.py` | structlog-based dual-sink logging; closed 13-member `LogEvent` enum (TOOL_START/END/FAILED, LLM_CALL/END/FAILED, STEP_BEGIN/END, RUN_BEGIN/END, BOOT_BEGIN/END, ERROR reserved); `setup_logging()`, `log_event()`, `bind_run_context()`, `call_scope()`, `classify_failure()`/`log_failure()` (D8 handled-failure fields), `StartupCollector`/`finish_startup()`/`emit_boot_begin()` (startup digest); structured sink wired to `sqlite_log.py` |
| `vault.py` | Immutable `VaultSnapshot` built once at startup: `[secrets]`/`[values]` sections, legacy flat layout (all keys `[secrets]`, one warning), actionable `ConfigError` on other tables, mixed layout, duplicate keys or non-string values |
| `secret_masking.py` | `SecretRegistry`, the single masking set (`[secrets]` values, credential-tagged config fields, MCP `env`/`headers` values, OAuth tokens registered at run time); `log_needles()` (>= 6 chars, write-time) and `all_needles()` (no minimum, shell and read-time) |
| `react_loop.py` | Canonical ReAct loop logic; receives a `ReactContext` dataclass with all deps and mutable state; emits structured lifecycle events |
| `tool_formatting.py` | Pure presentation helpers for tool calls/results (icons, brief/call/result formatters, compact args repr); extracted from `react_loop.py`, re-exported there for backward compat |
| `native_turns.py` | OpenAI native tool-call wire-shape helpers (append tool-result messages, linearize native turns); extracted from `react_loop.py`, re-exported there |
| `sqlite_log.py` | SQLite WAL structured log store; schema/indexes, single-writer queue ingestion (`SQLiteQueueHandler` → bounded queue → `SqliteLogWriter` thread, batched INSERT), 30-day time-based DELETE retention, graceful degradation to prose-only |
| `backfill_log_store.py` | One-time CLI to import legacy `agent.jsonl` + `agent.jsonl.*.gz` archives into `agent_logs.sqlite` |
| `agent_runtime.py` | Construction-time policy via `RuntimeProfile` enum (ON_DEMAND_SUBAGENT, SCHEDULED_AGENT, PLAN_STEP_AGENT, DIAGNOSTIC_AGENT) for sub-agents; `AgentRuntime.create` builds `SubAgentRunner` products |
| `sub_agent_supervisor.py` | Sub-agent lifecycle (admission, execution, cleanup, callbacks) via `SubAgentSupervisor`; `SupervisionOptions` + `SubmissionRequest` dataclasses |
| `vector_utils.py` | Vector math utilities for embeddings; `cosine_similarity(a, b) → float` |
| `tool_registry.py` | MCP tool registry |
| `tool_index.py` | Semantic tool search via embedding cosine similarity; persists to `data/tool_index.json` |
| `memory_store.py` | `MemoryStore` (KV), `ShortTermMemory`, `WorkingMemory`, `ResultsMemory`, `LongTermMemory` |
| `graph_memory.py` | Opt-in LadybugDB entity/relationship store; `GraphMemoryStore` + `GraphMemoryWriter` |
| `backfill_graph_memory.py` | One-time CLI **and backfill engine** — imports `data/longterm_memory.json` into the graph store (`BackfillResult`, `backfill_longterm_to_graph` live here) |
| `scheduler.py` | Cron jobs via `scheduler.toml` (single source of truth); uses `croniter` |
| `mcp_client.py` | MCP server client — stdio (subprocess) and http transports |
| `skill_registry.py` | Discovers Agent Skills from `skills/<name>/SKILL.md`; `skill_load(id)` resolves IDs by exact `get` |
| `telegram_interface.py` | Telegram bot with allowlist/pairing security, streaming, inline confirmations |
| `telegram_formatter.py` | Pure formatting: md→html, message splitting, job list formatting |
| `telegram_commands.py` | All `/` command handlers |
| `telegram_mcp_commands.py` | `/mcp` Telegram subcommand family (status/on/off/info/list/auth, tool-defs snapshot refresh); split from `telegram_commands.py` |
| `telegram_callbacks.py` | Inline-button callback handlers (split from `telegram_commands.py`) |
| `telegram_models_browse.py` | `/models` browsing state: cache-aware automatic-refresh rule (`needs_automatic_refresh`), 60 s monotonic `AutomaticRefreshGate`, captured `CatalogSnapshot`, bounded expiring per-message `BrowseStore` and opaque `modelsnav:` callbacks; weakly held per-message `MessageGate`s serialize nav/Refresh/selection edits of one message so a stale edit never overwrites a newer replacing edit |
| `turn_completion.py` | `await_to_completion(work)`: waits for a future (task or executor future) with `asyncio.wait` (never cancelling it or consuming its outcome while waiting), keeps waiting through repeated waiter cancellation, then re-raises the first cancellation once the work finishes (a work `KeyboardInterrupt`/`SystemExit` still wins; a work failure under cancellation is logged); keeps the Telegram session gate held until executor work actually ends |
| `prompt_builder.py` | System prompt assembly; re-exports `estimate_tokens` from `token_estimator.py` for backward compat |
| `token_estimator.py` | Two-layer token counting: tiktoken (OpenAI models) + conservative heuristic fallback |
| `context_manager.py` | Auto-compaction when the estimated input exceeds `agent.compaction_threshold_tokens` (model-independent); one attempt per request: goal + last two messages (whole native call/result spans) unchanged, only a nonempty middle is summarized, empty middle = no change/no truncation; summary goes through the pinned client with its own attempt state (`react_loop._summarize_on_pin`); a failed/empty summary or invalid candidate raises `CompactionFailedError` → original history sent, warning logged, automatic attempts disabled for that run only (`_LoopState.auto_compaction_disabled`), cancellation propagates unwarned. The legacy threshold/`force` capping/tightening path has been removed. |
| `context_monitor.py` | Informational estimated-input monitor; `ContextSnapshot` (immutable counts, threshold, model identity, turn, liveness) + `ContextMonitor` (push snapshot per turn, reference swap); `group_tool_defs_by_server` |
| `confirmation.py` | Thread-safe confirmations via `threading.Event`; the depth-0 `ConfirmationManager` owns the `GrantLedger` (`check(tool, dir)` / `add(...)` / `clear_prompt_scope()` / `clear_all()`) — prompt- and session-lifetime file-op grants with sink-side veto for `shell`/`secret_get` (grants for those tools are never stored); sub-agent coordinators delegate via `_coordinator`; scopes expire on run completion |
| `path_policy.py` | Frozen access-control policy; Tier 0 (prohibited — hardcoded + config `prohibited_dirs`) / Tier 1 (workspace/downloads/results rw, skills r) / Tier 2 (unrecognised); `classify(realpath, operation) → PROHIBITED\|ALLOWED\|UNRECOGNISED`; constructed once at startup — fail-closed on error |
| `trace_context.py` | `r-<8 hex>` trace IDs for log correlation across agents/sub-agents/scheduler |
| `sub_agent_registry.py` | Tracks all active `SubAgentRunner` instances for `/agents` command |
| `prompt_registry.py` | ULID prompt-ID registry with dual-write persistence (event log + snapshot archive); `search()`, `show()`, `find_in_archive()`, in-memory eviction at 100, `SearchPage` dataclass; `prompts.jsonl` (event log) + `prompts_archive.jsonl` (snapshot archive) |
| `token_usage.py` | Per-model daily prompt/completion counters; thread-safe registry |
| `execution_plan.py` | DAG-based plan generation and execution with parallel/sequential orchestration |
| `strategy_memory.py` | Learned task-type-to-approach persistence and context injection |
| `prompt_loader.py` | Jinja2-based prompt section management with validation and mode filtering. `build_system_prompt` takes an optional `template_family` (`system` or `sub-agent`; anything else raises `ValueError`) that selects the Markdown directory independently of `mode`, which only filters sections; when omitted, direct callers keep legacy inference (`mode == "sub-agent"` → child directory). Live assembly (`react_loop._assemble_system_prompt`) always passes it: Main (incl. `/resume`), on-demand, scheduled and diagnostic runs use `system` filtered by the configured `creativity_mode` (even when it is named `sub-agent`); only plan steps (depth-gated `prompt_variant == "sub-agent"`) use `sub-agent` with `sub-agent` filtering and render their parent summary. Other depth-1 variants (e.g. `planner`) change filtering only. Fallbacks: missing `prompts/system` → legacy Python template (even if the child directory exists); missing child directory → system Markdown with the original mode |
| `error_registry.py` | Error type registry with retry policies for agent recovery |

## Testing

**Fixtures** in `tests/conftest.py`:
- `minimal_config` — valid raw config dict
- `mock_llm_response` — factory returning MagicMock LLM with scripted JSON responses
- `finish_response` / `shell_response` — standard JSON action strings
- `mock_subprocess` — patches `subprocess.run`
- `tmp_agent_dir` — temp dir with `data/`, `downloads/`

**Execution harness** (`tests/execution_harness.py`): `ScriptedLLM`, `RecordingExecutor`, `run_react()` for deterministic multi-step ReAct testing without network, Telegram, or graph DB.

**Graph memory tests:** `test_graph_memory_e2e.py` uses `pytest.importorskip("ladybug")` — entire module skips when ladybug not installed. `test_graph_memory_integration.py` tests wiring without real DB. **Ladybug IS installed** in the project venv (`.venv/`, Python 3.14, ladybug 0.18.3) — the e2e tests run and pass (6/6). They do NOT skip in this environment.

**nsjail VM tests (Linux smoke, automated):** `tests/nsjail/` exercises a **real nsjail binary** inside a Lima VM (`nsjail-test`, Ubuntu aarch64, nsjail auto-provisioned by the session fixture; `limactl shell nsjail-test` for manual access). `tests/nsjail/test_nsjail_config_e2e.py` uses the production `NsjailConfigBuilder.render()`, `NsjailLaunch.argv()` and `open_config_fd()` with a guest test launcher. Unit tests in `tests/test_builtin_executor.py` cover the production shell wrapper's subprocess wiring separately. The suite is included in `make test` and **skips with a visible reason** when Lima is absent (`brew install lima`). Add jail-side smoke coverage (mounts, read-only skills vs. writable results, host-readable handoff, mandatory mount failures) in the e2e file rather than running manual checks. Interactive Telegram behavior (confirmation buttons and `/reset`) is covered by unit tests instead (`test_subagent_confirm_grants.py`, `test_grant_ledger.py`, `test_pending_confirmations.py`).

**Full suite baseline:** `make check` (lint + test) yields **2332 passed, 2 skipped** (as of the add-log-detail-tool change, Sept 2026; the count grows with the suite — trust `make check` output over this number). The two skips are pre-existing and platform/intentional: (1) `test_path_policy.py::TestIsContained::test_normcase_case_insensitive` skips on macOS because `os.path.normcase` is a no-op on case-insensitive filesystems; (2) `test_consent_scope_wording.py::test_vision_query_scope_line` carries an intentional `@pytest.mark.skip` placeholder (heavy ReactContext mock, covered by other lanes). Neither is related to dependencies or missing packages — no test skips due to a missing package. A change is green when it introduces **zero new skips** relative to this baseline.

**Mocking:** Tests use `unittest.mock` (MagicMock, patch). No external mocking frameworks.

## Conventions & Gotchas

- **`vulture_whitelist.py`** must be updated when adding new public API symbols that vulture flags as unused (Protocol methods, dataclass fields, logging overrides, backfill API).
- **`prompt_builder.py`** re-exports `estimate_tokens`/`estimate_messages_tokens` from `token_estimator.py`. New token-estimation code goes in `token_estimator.py`; keep the re-export in `prompt_builder.py` for backward compat.
- **`react_loop.py`** is the canonical loop logic. `agent_controller.py` delegates to it. Don't add loop logic to the controller.
- **Config migration** is incremental. New code should use `app_cfg` (typed `AppConfig`); old code may still access `cfg` dict. Both are passed through `_run()`.
- **Graph memory** is opt-in. Always guard with `if graph_memory_store is not None:` or check `app_cfg.graph_memory.enabled`. The `memory_graph_*` built-in tools return graceful errors when unavailable.
- **Sub-agents** have depth limit 1 — they cannot spawn further sub-agents.
- **Skill activation** is `skill_load(id)` only (exact registry ID). Dispatch is deferred with no I/O: a placeholder is sunk and a `_PendingLoad` recorded; `react_loop` resolves it before the next model send (stage A before compaction, stage C after). FULL = `[skill <id> activated · <call_id>]` + the whole path-substituted SKILL.md, authorized like `file_read` (`FileTools._gate`, grants keyed `skill_load`, never cross-matched with `file_read`). SHORT ("already active") only when the same-ID activation message is intact (identity + content) in both native and linearized forms and a non-prompting re-check passes. Activations live in `_LoopState` only — never checkpointed, persisted or restored; compaction/linearization prune or remap them. Every exit finalizes pending placeholders (`_finalize_pending_skill_loads`) and closes each dispatch span once. `file_read` of SKILL.md never counts as activation. The send gate raises `_SkillSendInvariantError` (programmer error, never an LLM failure).
- **Manual `/compress`** (`AgentController.compress_context`) obtains an owned summary client per invocation from the injected `run_client_factory` (`_summarize(require_admission=True)`), closes it once admitted (success, provider failure, cancellation, any propagating exception), and never borrows `self.llm` or a finished run's pin. A missing factory or failed admission returns an actionable failure and leaves short-term history unchanged (no deterministic fallback); a provider/SDK failure (any ordinary exception from the chat call, never re-raised or formatted), cancellation (before the call or while the reply is in flight), or an empty/whitespace/non-string result likewise leaves history untouched and reports a fixed-label failure (never provider text), and publishes nothing; success publishes one stripped `[Compressed context summary]` assistant entry; it never disables a later run's automatic compaction; `reset_task` keeps its separate fallback behaviour.
- **File access control** is a two-stage gate: classification (`path_policy.py`'s PathPolicy) always runs *before* the ledger check. **GrantLedger** lives on the depth-0 `ConfirmationManager`; sub-agent coordinators delegate via `_coordinator`. `shell`/`secret_get` are veto-ed at the ledger sink — grants for those tools are never stored.
- **LLM failure recovery is durable-only.** `react_loop._handle_llm_error` never waits: cancellation wins; non-retryable/headless failures return fixed guidance; an eligible retryable failure (`ReactContext.checkpoint_recovery_eligible`, default false, enabled only for Telegram root/`/resume` in `main.py`) saves a format-2 checkpoint and offers `/resume` only after the owner-backed `CheckpointStore.save` + `recovery_available` verification, otherwise says it cannot be resumed (no memory-only retry). A resumed owner's unretired snapshot is never rewritten before a send. `/resume` admits the *active* model once (`AgentController._run_with_checkpoint_owner`; the saved `model_id` is evidence only, validated but never compared) and announces a model change through the progress callback (`_announce_model_handoff`). The send gate (`retire_before_send`) retires the exact snapshot immediately before the transport send. `llm_error_handling.retry_timeout_seconds` is a rejected removed key; old `llm_retry:` Telegram buttons hit the inert `cb_llm_retry` (expired + `/resume` guidance).
- **PID file locking** in `main.py` uses `fcntl.flock()` — the OS releases the lock on process exit, so stale PID files from crashes are handled automatically.
- **Logging:** `structlog` integrated with stdlib, one processor chain → dual sink under `~/.local/state/<agent_name>/logs/`: SQLite store `agent_logs.sqlite` (primary, structured, WAL mode, indexed) + `agent.log` (prose `[label trace] message` with source tags like `[main]`, `[sa-<id>]`, or a scheduled job's `[<job-tag>]`, secondary). Structured lifecycle events — the closed 13-member `event_type` taxonomy (`TOOL_START/END/FAILED`, `LLM_CALL/END/FAILED`, `STEP_BEGIN/END` at DEBUG so not stored by default, `RUN_BEGIN/END`, `BOOT_BEGIN/END`, `ERROR` reserved with no emitters) with `trace`/`agent` identity — are emitted by the react loop and its direct collaborators and are stored as rows in `agent_logs.sqlite`; plain `logger.` records from other modules flow through the shared chain without an `event_type` field. Besides the original eight columns the store has 16 analysis columns (`boot_id`, `call_id`, `parent_call_id`, `step`, `tool`, `server`, `model`, `provider`, `error_type`, `outcome`, `introspection` NOT NULL DEFAULT 0, `dur_ms`, `exit_code` (replaces the legacy `exit` key), `http_status`, `tokens_in`, `tokens_out`), added in place to existing stores; other fields stay in `extra`. Handled failures carry `error_type`/`err` fields via `agent_logging.log_failure` (class-only where a component's privacy contract forbids the message); exception tracebacks are not persisted. Every record of a `log_query`/`log_detail` call carries `introspection = 1` (bound by `builtin_executor.execute()` for `INTROSPECTION_TOOLS`), their `args` are only `fp=<12 hex>` and TOOL_END adds `rows`; the old `log_query:` audit line is gone. Startup WARNING/ERROR records are collected from `setup_logging` until `finish_startup()` (end of Telegram `_post_init`, or `main._run` exit when startup ends earlier) and sent once as a grouped digest to `allowed_ids`; BOOT_END carries the counts. Free-text caps: `msg`/`args`/`goal` 8,000 chars, `err` 65,536. The store uses a single-writer queue (`SQLiteQueueHandler` → bounded queue → `SqliteLogWriter` thread, batched INSERT), 30-day time-based `DELETE` retention at startup and daily with `PRAGMA wal_checkpoint(TRUNCATE)`, and degrades to prose-only if the store is unwritable. The optional graph-memory component is isolated to `graph_memory.log` (daily gzip rotation, 30 backups), stdout limited to WARNING+, with no trace/agent identity bound. The `log_query` built-in tool queries the full 30-day store via indexed SQL (exact `total_matched`, no window-saturation fields) for self-analysis; every returned record carries its immutable store `id`, and `before_id` pages the match set newest→oldest over `id`-ordered pages (walk completion is empty-page exhaustion — never count comparison against `total_matched`, which grows on a live store). The companion `log_detail` tool reads one record by `id` at full fidelity (no per-field truncation, 65536-char cap; oversized records dump redacted artifacts under `results/<trace>/`). Operator note on secret redaction (two layers): (1) at ingestion, `agent_logging`'s shared structlog redactor masks free-text fields (never the generated fields such as `trace`, `call_id`, `tool`, `error_type` or counters) with `SecretRegistry.log_needles()` (values of at least 6 characters), before truncation; short `[secrets]` keys are named in a startup warning; (2) at read time, `log_query`, `log_detail`, their oversized dump artifacts and shell output artifacts are redacted again with `SecretRegistry.all_needles()` (no minimum length; includes OAuth tokens registered after a record was written). The vault is read once at startup, so a key added to the vault file takes effect for masking only after a restart. Each secret is matched literally and in its JSON-escaped forms; text that still decodes to a secret is treated as leaking it. Decoding understands JSON string escapes (`\"`, `\u0022`, surrogate pairs), Python escapes (`repr()` output, `\xHH`, `\uXXXX`, `\UXXXXXXXX`, octal, `\N{NAME}`, backslash line continuation before LF, CRLF or CR; a malformed `\N{...}` name stays literal) and URL percent-encoding (`%XX`: every multi-byte UTF-8 character is read independently as UTF-8 or as Latin-1, so text assembled from differently encoded parts is covered, and a needle in any combination redacts; `+` is read both as itself and as a space), in any combination and layering, for up to 32 decode passes. Admission fails closed at the cap: at most 32 distinct decoded texts (the original included) are admitted and examined, and the 33rd distinct text marks the line as undecidable and replaces it (candidates are built lazily, so one overflow candidate is constructed and then discarded unexamined), so ambiguous characters that could form a needle are never passed through unexamined; characters no secret contains do not branch, so honest multilingual URLs are unaffected. Invalid UTF-8 percent bytes (`%C0%AF`, `%FF`, ...) that standard decoders turn into U+FFFD are not enumerated: when a vault secret contains U+FFFD such a run makes the line undecidable and it is replaced, otherwise they are read as Latin-1 only and malformed URLs pass through. No decoder ever grows the text (`+` to space preserves its length), and the pass cap prevents oscillation. Fail-closed rule: a literal or escaped secret is replaced in place; a line whose decoded form contains a secret is replaced whole by the placeholder; if the secret is spelled across lines the whole value is replaced; text that never finishes decoding (more than 32 passes or too many distinct decodings) is replaced as well. Base64 and other transforms are not decoded. Tradeoff: because read-time redaction has no minimum length, a very short vault value (for example one or two characters) can erase an ordinary line that merely decodes to it; this over-redaction is accepted deliberately. `log_detail` also removes `log_query`'s incidental 500-char-per-field shielding, so it relies on these two layers rather than on truncation. Backup: copy `agent_logs.sqlite` together with `agent_logs.sqlite-wal` (and `-shm`), or run `PRAGMA wal_checkpoint(TRUNCATE);` first and then copy the single file.
- **`tomli`** is used for TOML parsing (fallback for Python < 3.11 where `tomllib` is stdlib).
- **Prompt registry** uses a dual-write persistence pattern (ADR-0014): `prompts.jsonl` (append-only event log, crash-safe) + `prompts_archive.jsonl` (one self-contained snapshot line per finalized prompt, for search/show). In-memory records are capped at 100 finalized (`MAX_IN_MEMORY`); running records are never evicted. `search()` snapshots in-memory under lock then scans the archive lock-free — the only method that does file I/O outside the lock. `get()`/`by_trace()` stay in-memory-only for the hot path; `show()` is the archive-aware lookup.
