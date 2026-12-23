## ADDED Requirements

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

## MODIFIED Requirements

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
