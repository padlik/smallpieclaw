# agent-recovery Specification

## Purpose
Define structured tool errors and recovery behavior for agent execution.

## Requirements

### Requirement: Structured error fields
All tool outcomes SHALL include three new fields: `error_type` (string, kebab-case), `recoverable` (boolean), and `suggestion` (string, optional). These are populated by built-in tools and propagated by the ReAct loop.

#### Scenario: Shell timeout returns structured error
- **WHEN** a shell command times out after 10 seconds
- **THEN** the outcome includes `error_type: "tool_timeout"`, `recoverable: true`, `suggestion: "Try with timeout=30"`

### Requirement: Simple recovery for known transient errors
The executor SHALL automatically retry steps with `recoverable: true` and known `error_type` values (`tool_timeout`, `syntax_error`, `network_error`), up to 2 retries per step, with exponential backoff. Retries use the same tool and args. The executor SHALL NOT retry any step while the owning workflow's MCP uncertainty is latched, regardless of its `error_type` or `recoverable` value.

#### Scenario: Automatic retry on timeout
- **WHEN** a step fails with `error_type: "tool_timeout"`
- **THEN** the executor waits 2s, retries the same step, and if it succeeds, continues execution

#### Scenario: MCP may-have-run is never retried
- **GIVEN** a step's MCP call settled as may have run
- **WHEN** the step failure is reported with any `error_type`, including `tool_timeout`
- **THEN** the executor does not retry it and returns the fixed verify-before-retrying guidance

### Requirement: Complex recovery spawns diagnostic sub-agent
If a step fails with `recoverable: false` or exhausts retries, the executor SHALL spawn a diagnostic sub-agent with the task: "Analyze why this tool failed and suggest an alternative approach." The diagnostic result is fed back to the parent agent, which may emit a revised plan. The executor SHALL NOT spawn a diagnostic sub-agent or accept a revised plan while the owning workflow's MCP uncertainty is latched.

#### Scenario: Diagnostic re-planning
- **WHEN** a step fails with `recoverable: false` and `error_type: "permission_denied"`
- **THEN** a diagnostic sub-agent analyzes the failure, suggests using `sudo` or an alternative tool, and the parent re-plans

#### Scenario: No diagnostic after MCP uncertainty
- **GIVEN** a step's MCP call settled as may have run
- **WHEN** the step fails with `recoverable: false`
- **THEN** no diagnostic sub-agent is spawned and the parent does not re-plan

### Requirement: Recovery never retries planning failures
The executor SHALL NOT automatically retry steps where `error_type` indicates a planning failure (`wrong_model_for_task`, `fundamentally_wrong_approach`, `impossible_with_current_tools`). These are immediately escalated to Complex recovery.

#### Scenario: Wrong model selected
- **WHEN** a vision task is assigned to a non-multimodal model
- **THEN** the error `error_type: "wrong_model_for_task"` is escalated immediately — no automatic retry

### Requirement: Error type registry
The system SHALL maintain a registry of known `error_type` values, each mapped to: default `recoverable` flag, retry strategy (count, backoff), and whether it requires Complex recovery. Custom tools may register their own error types.

#### Scenario: Custom tool registers error type
- **WHEN** a new tool calls `register_error_type("api_rate_limited", recoverable=true, max_retries=3, backoff="linear")`
- **THEN** the executor applies this retry policy for that error type
### Requirement: MCP may-have-run uncertainty is latched in owner-scoped runtime state

A may-have-run MCP outcome SHALL latch uncertainty in a runtime state scoped to the owning workflow (an **operator turn** with its **turn-owned child** work and plan steps, or a **scheduled run**). The state SHALL be set only from the request's settlement, never from a model reply, tool result body, trace, result string, scheduling label, or model-authored field, and none of these SHALL clear it. Independent workflows SHALL be unaffected.

#### Scenario: Independent workflow is unaffected
- **GIVEN** one operator turn has latched uncertainty
- **WHEN** a separate scheduled run executes
- **THEN** its tools, retries, and diagnostics behave normally

#### Scenario: Not dispatched keeps ordinary handling
- **GIVEN** the owning workflow has no latched MCP uncertainty
- **AND** an MCP call is not dispatched
- **WHEN** the failure is handled
- **THEN** ordinary recovery and diagnostics apply and no uncertainty is latched

### Requirement: MCP may-have-run uncertainty ends the owning workflow

When uncertainty is latched, the workflow SHALL make no further model call, tool dispatch, retry, diagnostic launch, or replan, and SHALL discard actions from an in-flight model response. It SHALL return the fixed guidance "The MCP call may have run. Verify external state before trying again." without tool arguments or credentials. Existing trace, working-memory, and native call/result bookkeeping SHALL be preserved.

#### Scenario: Direct ReAct call may have run
- **GIVEN** an operator turn's ReAct loop issues an MCP tool call
- **WHEN** the call settles as may have run
- **THEN** the loop ends with the fixed guidance without another model call

### Requirement: MCP uncertainty overrides recoverability labels

MCP uncertainty is not a generic retryable `tool_timeout`. The stop SHALL be enforced independently of `error_type`, `recoverable`, or suggestion text.

#### Scenario: Recoverable label cannot override the stop
- **GIVEN** a workflow's uncertainty is latched
- **WHEN** a co-occurring error is marked `recoverable: true` or a model reply requests a retry
- **THEN** no retry, diagnostic, or replan is started

### Requirement: MCP uncertainty cancels admitted owned branches

When uncertainty is latched, the workflow SHALL cooperatively cancel already-admitted branches it owns under existing ownership rules, without rollback of earlier effects.

#### Scenario: Parallel owned branches are cancelled after uncertainty
- **GIVEN** a workflow has admitted parallel owned branches
- **WHEN** one branch's MCP call settles as may have run
- **THEN** the other already-admitted branches are cooperatively cancelled under existing ownership rules
- **AND** no new branch, tool call, or model call is admitted in that workflow
