# builtin-tool-execution Specification

## Purpose
Define the built-in tool execution framework: name-based dispatch, two-phase confirmation gating for dangerous/sensitive tools, and the enumeration contract for built-in tools (including `vision_query`, which is executed by the ReAct loop rather than executor dispatch).

## Requirements

### Requirement: Built-in tool dispatch is total and deterministic

The built-in executor MUST route every built-in tool call by tool name to exactly one
handler, and MUST return an error result (never raise) for an unknown name. This capability
governs the dispatch and confirmation *framework* only; the semantics of any individual tool
are owned by that tool's own capability (for example `secret_get` by `vault-runtime-lookup`,
`log_query` and `log_detail` by `runtime-log-introspection`,
`wait_for_any_agent` and `cancel_agent` by `sub-agent-council-control`, `context_profile` by
`context-monitoring`,
and structured error fields by `agent-recovery`)
and are unchanged by this behaviour.

#### Scenario: A known built-in routes to its handler
- **GIVEN** the built-in executor
- **WHEN** a caller invokes `execute` with a known built-in tool name and arguments
- **THEN** the call is routed to that tool's handler
- **AND** the returned result is that handler's own result, to which dispatch adds no transformation

#### Scenario: An unknown built-in returns an error result
- **GIVEN** the built-in executor
- **WHEN** a caller invokes `execute` with a tool name that is not a built-in
- **THEN** a result with `success = False` and a non-empty `error` is returned
- **AND** no exception is raised

#### Scenario: The built-in set is enumerable and stable
- **GIVEN** the built-in executor
- **WHEN** a caller queries `is_builtin` for a name or lists `all_tools`
- **THEN** the same fixed set of 24 built-in tools is enumerated by `is_builtin` and `all_tools`

#### Scenario: Dispatch result is independent of which internal module implements a handler
- **GIVEN** the built-in executor
- **WHEN** a caller invokes `execute` for a known built-in tool
- **THEN** the result depends only on the tool name and arguments, never on which
  internal module or function holds that handler's implementation
- **AND** a caller cannot distinguish, from `execute`'s result or from
  `is_builtin`/`all_tools` enumeration, which module implements a given handler

### Requirement: Dangerous and sensitive tools gate without overriding isolation

A built-in call that requires confirmation MUST NOT perform its effect until approved. In interactive mode the call that first determines confirmation is required MUST stage a token and request confirmation. The effect MUST execute only with approval and continued eligibility. Each tool's capability owns its confirmation criteria. Approval MUST NOT override shell isolation.

#### Scenario: Interactive confirmation is staged before any effect
- **GIVEN** a caller at interactive depth invokes a non-deferred built-in call that requires confirmation
- **WHEN** `execute` is called
- **THEN** the result indicates `requires_confirmation = True` with a confirmation token
- **AND** the tool's effect has not yet been performed

#### Scenario: Confirming a staged token performs the effect
- **GIVEN** a staged confirmation token from the staging call and the operation remains eligible
- **WHEN** the caller calls `confirm` with that token
- **THEN** the staged operation executes and returns its normal result

#### Scenario: Cancelling a staged token performs no effect
- **GIVEN** a staged confirmation token from the staging call
- **WHEN** the caller calls `cancel` with that token
- **THEN** the staged operation is discarded and its effect is never performed

#### Scenario: Headless sub-agent sensitive operations bridge to the operator
- **GIVEN** a sub-agent invokes a sensitive built-in that supports headless confirmation
- **WHEN** the operation would require confirmation
- **THEN** the operator is prompted out of band and the sub-agent blocks on the response
- **AND** the operation executes only if the operator approves, and is blocked on denial or timeout

#### Scenario: The set of confirmation-capable built-ins is fixed
- **GIVEN** the built-in executor
- **WHEN** the built-ins that gate through confirmation are enumerated
- **THEN** exactly nine built-ins gate: `shell`, `file_read`, `file_write`, `file_patch`, `file_diff`, `file_send`, `memory_graph_store`, `secret_get`, and `skill_load`

### Requirement: Eligible isolated shell calls retain confirmation modes

For eligible depth-0 calls, `shell_nsjail_confirm_mode` MUST preserve `always` (default; confirm dangerous patterns), `adaptive` (skip only `network` with network isolation), and `never` (skip dangerous-pattern confirmation). Dangerous-pattern categories remain `host_escape`, `network`, `resource`, `project`, and `policy`. Sub-agent shell restrictions remain unchanged.

#### Scenario: always mode confirms all dangerous shell patterns
- **GIVEN** `shell_nsjail_confirm_mode` is `"always"` and nsjail is active
- **WHEN** the caller submits a shell command classified as dangerous
- **THEN** the result indicates `requires_confirmation = True` with a confirmation token

#### Scenario: adaptive mode preserves its resource gate
- **GIVEN** `shell_nsjail_confirm_mode` is `"adaptive"` and nsjail is active
- **WHEN** the caller submits a shell command classified in the `resource` category
- **THEN** the result indicates `requires_confirmation = True`

#### Scenario: adaptive mode skips network patterns only with network isolation
- **GIVEN** `shell_nsjail_confirm_mode` is `"adaptive"` and nsjail is active
- **WHEN** a caller submits a shell command classified in the `network` category
- **THEN** the call requires confirmation if network isolation is off and skips it if network isolation is on

#### Scenario: adaptive mode still confirms project patterns
- **GIVEN** `shell_nsjail_confirm_mode` is `"adaptive"` and nsjail is active
- **WHEN** the caller submits a shell command classified in the `project` category
- **THEN** the result indicates `requires_confirmation = True`

#### Scenario: never mode skips all dangerous patterns when nsjail is active
- **GIVEN** `shell_nsjail_confirm_mode` is `"never"` and nsjail is active
- **WHEN** the caller submits a shell command classified in the `host_escape` category
- **THEN** the command runs without confirmation inside the jail
- **AND** read-only system mounts are not affected by attempted writes

#### Scenario: never mode allows project-category writes to host files through a writable mount
- **GIVEN** `shell_nsjail_confirm_mode` is `"never"` and nsjail is active
- **AND** the project directory is bind-mounted read-write at its original path
- **WHEN** the caller submits a `project`-category command to update a file in that directory
- **THEN** the command runs without confirmation inside the jail
- **AND** the update is visible on the host through the read-write bind mount

### Requirement: Shell registration does not imply availability

The built-in registry MUST retain `shell` when startup readiness is false. Native tool offers and textual discovery MUST omit it in that state, preserving unrelated tools. Direct and stale calls MUST return an actionable refusal. All shell callers MUST pass the same isolation check, including after approval. Known-unavailable calls MUST be refused without staging confirmation.

#### Scenario: Unavailable shell is refused instead of prompting
- **GIVEN** shell is known to be unavailable and `shell_nsjail_confirm_mode` is `"never"`
- **WHEN** an interactive caller submits a dangerous shell command
- **THEN** the call is refused without execution or a confirmation token

#### Scenario: Approval cannot override loss of isolation
- **GIVEN** a shell confirmation token was staged while shell was available
- **WHEN** the token is approved after the launcher becomes unavailable
- **THEN** the call is refused with no host execution

#### Scenario: Startup-unavailable shell is not offered
- **GIVEN** startup prerequisites for shell are missing
- **WHEN** the agent builds native tool offers or textual tool discovery results
- **THEN** shell is not offered, without removing unrelated tools
- **AND** a direct or stale shell call returns an unavailable result with restart guidance

#### Scenario: A headless caller cannot bypass isolation
- **GIVEN** isolation is unavailable for an otherwise eligible shell call
- **WHEN** a scheduled job, a sub-agent or a plan step calls shell
- **THEN** the call is refused without unconfined execution

#### Scenario: Sub-agents fail closed regardless of confirm mode
- **GIVEN** `shell_nsjail_confirm_mode` is `"never"` and nsjail is active
- **WHEN** a sub-agent submits a command blocked by the headless shell policy
- **THEN** the command is blocked regardless of confirm mode

### Requirement: The built-in tool set includes shell env management tools

The built-in executor MUST register `shell_env_set`, `shell_env_unset`, `shell_env_list`, and
`shell_env_get` as built-in tools, routed by name to their handlers in `builtin_tools/shell_env.py`.
They are not confirmation-capable.

Feature: Builtin tool execution
Rule: The built-in set grows from 17 to 21 tools. These tools are not confirmation-capable.

#### Scenario: shell_env_set is enumerated as a built-in
- **GIVEN** the built-in executor
- **WHEN** a caller queries `is_builtin("shell_env_set")` or lists `all_tools`
- **THEN** `shell_env_set` is reported as a built-in

#### Scenario: shell_env_unset is enumerated as a built-in
- **GIVEN** the built-in executor
- **WHEN** a caller queries `is_builtin("shell_env_unset")` or lists `all_tools`
- **THEN** `shell_env_unset` is reported as a built-in

#### Scenario: shell_env_list is enumerated as a built-in
- **GIVEN** the built-in executor
- **WHEN** a caller queries `is_builtin("shell_env_list")` or lists `all_tools`
- **THEN** `shell_env_list` is reported as a built-in

#### Scenario: shell_env_get is enumerated as a built-in
- **GIVEN** the built-in executor
- **WHEN** a caller queries `is_builtin("shell_env_get")` or lists `all_tools`
- **THEN** `shell_env_get` is reported as a built-in

#### Scenario: shell env tools are not confirmation-capable
- **GIVEN** the built-in executor
- **WHEN** the confirmation-capable built-ins are enumerated
- **THEN** exactly nine built-ins gate: `shell`, `file_read`, `file_write`, `file_patch`, `file_diff`, `file_send`, `memory_graph_store`, `secret_get`, and `skill_load`
- **AND** `shell_env_set`, `shell_env_unset`, `shell_env_list`, and `shell_env_get` are not in the confirmation-capable set

### Requirement: `vision_query` is a declared built-in executed by the ReAct loop

`vision_query` MUST be enumerated among the built-in tools but MUST be executed by the
ReAct loop rather than by the built-in executor's dispatch, because it needs LLM access the
executor does not hold. The built-in executor's dispatch MUST NOT hold a handler for it.

#### Scenario: vision_query is enumerated as a built-in
- **GIVEN** the built-in executor
- **WHEN** a caller queries `is_builtin("vision_query")` or lists `all_tools`
- **THEN** `vision_query` is reported as a built-in

#### Scenario: vision_query is executed by the ReAct loop, not executor dispatch
- **GIVEN** the ReAct loop processing a `vision_query` tool call
- **WHEN** the tool is handled
- **THEN** the ReAct loop performs the vision query directly
- **AND** invoking `execute` with `vision_query` on the built-in executor does not itself perform a vision query

### Requirement: Confirmation grants are directory-scoped and expire by lifetime

Confirmation prompts SHALL offer Confirm (prompt-lifetime grant), Till /reset (session-lifetime grant), and Deny, with the `approval-grants` semantics (ADR-0027). Grants are scoped to tool and directory on the depth-0 `GrantLedger`; there is no per-tool blanket approval or tool-name approval set. `shell` and `secret_get` never hold standing grants (sink-side veto).

Feature: Builtin tool execution
Rule: Per-prompt TTL — the operator approves for the current task, not forever.

#### Scenario: Prompt grant expires when the run ends
- **GIVEN** the operator pressed Confirm for `(file_read, /data)` during prompt #7
- **WHEN** prompt #7's run ends (results presented or error)
- **THEN** the prompt-lifetime grant is cleared
- **AND** prompt #8 starts without that grant — access to `/data` prompts again

#### Scenario: /reset clears session grants
- **GIVEN** the operator pressed "Till /reset" for `(file_write, /data)`
- **WHEN** the operator runs `/reset`
- **THEN** the session-lifetime grant is cleared
- **AND** subsequent sensitive `file_write` calls under `/data` re-prompt the operator

#### Scenario: Sub-agent prompt grant expires with its run
- **GIVEN** a turn-owned child's confirmation received a prompt-lifetime Confirm carrying that child's run identity
- **WHEN** the child run completes
- **THEN** the grant is removed from the depth-0 ledger

#### Scenario: Grant is scoped to a directory and tool
- **GIVEN** a prompt-lifetime grant `(file_write, /data/reports)`
- **WHEN** `file_write` targets `/data/other.txt` or `file_read` targets `/data/reports/q1.txt`
- **THEN** a confirmation prompt is sent in both cases

### Requirement: Headless confirm bridge routes turn-owned children through the depth-0 coordinator

The `_headless_confirm_bridge` SHALL serve only turn-owned on-demand sub-agents, routing their sensitive file-operation confirmations through the active operator turn's depth-0 coordinator. Before prompting, the bridge SHALL consult the depth-0 `GrantLedger` for a grant that covers the tool and directory and is valid for the requesting child run; a covering grant satisfies the confirmation without a prompt. Scheduled runs SHALL NOT use the bridge, the ledger, or the coordinator: an operation needing approval is denied noninteractively before any token is staged or prompt rendered.

Feature: Builtin tool execution
Rule: The `ConfirmationManager` (the coordinator) owns the `GrantLedger`. The `BuiltinExecutor` holds a `_coordinator` reference during a run, set at run start and set to `None` at run end. A sub-agent's prompt-lifetime grant is scoped to its own run and never covers the operator or sibling runs.

#### Scenario: Turn-owned child op satisfied by a covering grant
- **GIVEN** the depth-0 ledger holds a grant `(file_read, /data)` valid for the requesting child run
- **WHEN** that child attempts a sensitive `file_read` under `/data`
- **THEN** the operation is satisfied via `confirm(token)` without an operator prompt
- **AND** zone classification still ran first inside `execute()` — only the zone-triggered confirmation was satisfied by the grant

#### Scenario: Turn-owned child op prompts when no grant covers it
- **GIVEN** no ledger grant covers `(file_write, /data/x.txt)` for the requesting child run
- **WHEN** that child attempts a sensitive `file_write`
- **THEN** the operator is prompted with Confirm, Till /reset, and Deny controls
- **AND** the child blocks until the operator responds or the confirmation times out

#### Scenario: Coordinator is None after run end (fail-closed)
- **GIVEN** the prompt's run has ended and the executor's `_coordinator` reference is set to `None`
- **WHEN** an orphaned sub-agent attempts a sensitive `file_read`
- **THEN** the operation is blocked without prompting the operator because the coordinator is `None`
- **AND** the sub-agent receives a fail-closed error result indicating the confirmation bridge is unavailable

#### Scenario: Confirmation decision is signalled atomically
- **GIVEN** a turn-owned child's confirmation prompt is pending and the operator presses Confirm
- **WHEN** the coordinator's `signal_headless_confirmation(token, approved)` is called
- **THEN** the result is recorded and the confirmation event is signalled in a single method call
- **AND** no concurrent sub-agent thread can observe the event set without the result already recorded

#### Scenario: Scheduled run is denied before any staging or prompt
- **GIVEN** a scheduled run attempts a sensitive file operation that needs operator approval
- **WHEN** the approval boundary is reached
- **THEN** the operation is denied noninteractively
- **AND** no token is staged, no prompt is rendered, and neither the ledger nor the coordinator is consulted

### Requirement: All confirmation signaling flows through a single coordinator

The `ConfirmationManager` SHALL own the signaling (Event + result dict + token lifecycle) for all four confirmation flow types: tool confirmation at depth 0, tool confirmation at depth ≥ 1 (headless bridge), step extension, and LLM error retry. The `BuiltinExecutor` SHALL delegate headless confirmation wait/signaling to the coordinator via `request_headless_confirmation()` and `signal_headless_confirmation()`.

Feature: Builtin tool execution
Rule: The coordinator owns Event lifecycle and the depth-0 `GrantLedger`; the executor owns tool staging (`_pending`), zone context (`_zone_paths`, `_zone_trackers`), and execution (`confirm`/`cancel`). The coordinator is transport-agnostic — the Telegram prompt callback is passed at call time, not stored on the coordinator.

#### Scenario: Headless bridge delegates to coordinator
- **GIVEN** a turn-owned sub-agent requests confirmation for a sensitive file operation and no ledger grant covers it
- **WHEN** the headless confirm bridge calls `coordinator.request_headless_confirmation()`
- **THEN** the coordinator creates a `threading.Event`, stores it in its own `_headless_confirm_events` dict, calls the provided prompt function, and blocks on the event
- **AND** the executor's `_headless_confirm_events` and `_headless_confirm_results` dicts are not used

#### Scenario: Telegram callback signals through coordinator
- **GIVEN** a sub-agent confirmation is pending and the operator responds via Telegram
- **WHEN** the Telegram callback handler calls `coordinator.signal_headless_confirmation(token, approved)`
- **THEN** the coordinator atomically pops the event from its `_headless_confirm_events` dict, writes the result to its `_headless_confirm_results` dict, and sets the event
- **AND** no grant is created or mutated outside the coordinator's ledger

#### Scenario: Headless confirmation timeout fails closed
- **GIVEN** a sub-agent confirmation is pending and the operator does not respond within the timeout
- **WHEN** the coordinator's `request_headless_confirmation()` times out
- **THEN** the coordinator cleans up its event and result entries
- **AND** the bridge returns a fail-closed error result without executing the tool

#### Scenario: Prompt function is passed at call time
- **GIVEN** the headless confirm bridge needs to prompt the operator
- **WHEN** the bridge calls `coordinator.request_headless_confirmation()`
- **THEN** the Telegram prompt function is passed as a parameter from the executor's stored `_subagent_confirm_prompt_fn`
- **AND** the coordinator does not store the prompt function as an attribute

### Requirement: wait_for_any_agent and cancel_agent are registered built-ins

The built-in executor SHALL register `wait_for_any_agent` and `cancel_agent` as built-in tools, routed by name to their handlers in `builtin_tools/agents.py`. They are not confirmation-capable.

Feature: Builtin tool execution
Rule: The built-in set grows from 15 to 17 tools. The new tools are not confirmation-capable.

#### Scenario: wait_for_any_agent is enumerated as a built-in
- **GIVEN** the built-in executor
- **WHEN** a caller queries `is_builtin("wait_for_any_agent")` or lists `all_tools`
- **THEN** `wait_for_any_agent` is reported as a built-in

#### Scenario: cancel_agent is enumerated as a built-in
- **GIVEN** the built-in executor
- **WHEN** a caller queries `is_builtin("cancel_agent")` or lists `all_tools`
- **THEN** `cancel_agent` is reported as a built-in

#### Scenario: New tools are not confirmation-capable
- **GIVEN** the built-in executor
- **WHEN** the confirmation-capable built-ins are enumerated
- **THEN** exactly nine built-ins gate: `shell`, `file_read`, `file_write`, `file_patch`, `file_diff`, `file_send`, `memory_graph_store`, `secret_get`, and `skill_load`
- **AND** `wait_for_any_agent` and `cancel_agent` are not in the confirmation-capable set

#### Scenario: shell cannot hold a standing grant via any sub-agent confirmation path
- **GIVEN** a sub-agent confirmation prompt for `shell` is rendered
- **WHEN** the operator responds
- **THEN** the prompt offers Confirm and Deny only, and no standing grant for `shell` is ever stored (sink-side veto at the ledger)
- **AND** `shell` remains always-blocked for sub-agents regardless of any grant

### Requirement: context_profile is a registered built-in tool

The built-in executor SHALL register `context_profile` as a built-in tool, routed by name to its handler. The tool returns a JSON snapshot of the current context-window consumption from the `ContextMonitor`. It is not confirmation-capable and is executed by the built-in executor's dispatch (not by the ReAct loop).

Feature: Builtin tool execution
Rule: The built-in set grows from 21 to 22 tools. This tool is not confirmation-capable.

#### Scenario: context_profile is enumerated as a built-in
- **GIVEN** the built-in executor
- **WHEN** a caller queries `is_builtin("context_profile")` or lists `all_tools`
- **THEN** `context_profile` is reported as a built-in

#### Scenario: context_profile is not confirmation-capable
- **GIVEN** the built-in executor
- **WHEN** the confirmation-capable built-ins are enumerated
- **THEN** exactly nine built-ins gate: `shell`, `file_read`, `file_write`, `file_patch`, `file_diff`, `file_send`, `memory_graph_store`, `secret_get`, and `skill_load`
- **AND** `context_profile` is not in the confirmation-capable set

#### Scenario: context_profile returns context snapshot JSON
- **GIVEN** the agent calls `context_profile` with no arguments
- **WHEN** the tool executes
- **THEN** the result SHALL be a JSON object whose field contract is owned by the `context-monitoring` capability
- **AND** the result SHALL have `success = True`

### Requirement: log_detail is a registered built-in tool

The built-in executor SHALL register `log_detail` as a built-in tool, routed by name to its handler in `builtin_tools/secrets_log.py` (beside the `log_query` handler). The tool returns one full log record by store `id`; its read semantics are owned by `runtime-log-introspection`. It is not confirmation-capable.

Feature: Builtin tool execution
Rule: The built-in set grows from 22 to 23 tools. The new tool is not confirmation-capable.

#### Scenario: log_detail is enumerated as a built-in
- **GIVEN** the built-in executor
- **WHEN** a caller queries `is_builtin("log_detail")` or lists `all_tools`
- **THEN** `log_detail` is reported as a built-in

#### Scenario: log_detail is not confirmation-capable
- **GIVEN** the built-in executor
- **WHEN** the confirmation-capable built-ins are enumerated
- **THEN** exactly nine built-ins gate: `shell`, `file_read`, `file_write`, `file_patch`, `file_diff`, `file_send`, `memory_graph_store`, `secret_get`, and `skill_load`
- **AND** `log_detail` is not in the confirmation-capable set

### Requirement: skill_load is a registered confirmation-capable built-in

The built-in executor SHALL register `skill_load` as a built-in tool routed by name to its handler in `builtin_tools/`, with one required string argument `id`. `skill_load` is confirmation-capable and uses the existing staged-token, `confirm` and `cancel` lifecycle. Its activation and lifecycle-span semantics are owned by `skill-activation`.

Feature: Builtin tool execution
Rule: The built-in set grows from 23 to 24 tools. The confirmation-capable set grows from 8 to 9.

#### Scenario: skill_load is enumerated as a built-in
- **GIVEN** the built-in executor
- **WHEN** a caller queries `is_builtin("skill_load")` or lists `all_tools`
- **THEN** `skill_load` is reported as a built-in

#### Scenario: skill_load is confirmation-capable
- **GIVEN** the built-in executor
- **WHEN** the confirmation-capable built-ins are enumerated
- **THEN** `skill_load` is in the confirmation-capable set

#### Scenario: Initial skill_load dispatch stages no token
- **GIVEN** a caller invokes `execute` for `skill_load` with a registered ID
- **WHEN** dispatch returns
- **THEN** the result is deferred, not `requires_confirmation`, and no confirmation token is staged

#### Scenario: A later full load stages and settles through the existing lifecycle
- **GIVEN** a deferred `skill_load` whose later full load requires confirmation
- **WHEN** the full load is attempted
- **THEN** a token is staged at that time and settled only by `confirm` or `cancel`

#### Scenario: Other confirmation-capable built-ins still stage immediately
- **GIVEN** a caller invokes `execute` for `file_read` on a path that requires confirmation
- **WHEN** dispatch returns
- **THEN** the result is `requires_confirmation = True` with a staged token, unchanged by `skill_load`
