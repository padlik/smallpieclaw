## ADDED Requirements

### Requirement: Plan timeout resolves live MCP requests by handoff state

Before a timed-out plan returns, the executor SHALL resolve its live MCP requests against their handoff state: undispatched requests are withdrawn, and unresolved dispatched requests latch the owning workflow's uncertainty. When uncertainty is latched, before or during the timeout, the plan failure SHALL carry the fixed verify-before-retrying guidance instead of the generic timeout text, even if a child's result is absent from its returned future.

#### Scenario: Plan times out after a step's MCP call may have run
- **GIVEN** a plan step has handed an MCP call to the SDK without a definitive reply
- **WHEN** the plan timeout expires and the step's result never reaches the executor
- **THEN** the plan fails with the fixed verify-before-retrying guidance instead of the generic timeout text
- **AND** no step is retried, no diagnostic is spawned, and no second MCP invocation occurs

#### Scenario: Plan times out before dispatch
- **GIVEN** the owning workflow has no latched MCP uncertainty
- **AND** a plan step's MCP call is still queued and not dispatched
- **WHEN** the plan timeout expires
- **THEN** the call is withdrawn and the plan returns the generic timeout failure

### Requirement: MCP uncertainty stops further plan steps

When uncertainty latches during plan execution, the executor SHALL admit no further steps and SHALL cooperatively cancel already-running steps under existing ownership rules.

#### Scenario: Parallel steps stop after one step may have run
- **GIVEN** two independent plan steps are running in parallel and a dependent step is pending
- **WHEN** one running step's MCP call settles as may have run
- **THEN** the other running step is cooperatively cancelled under existing ownership rules
- **AND** the dependent step is not dispatched and the plan fails with the fixed guidance

## MODIFIED Requirements

### Requirement: Plan execution timeout
The executor SHALL enforce a configurable timeout per plan execution (default 300s). If the timeout is exceeded, running sub-agents are cancelled and the plan returns a failure. When no MCP uncertainty is latched, the failure SHALL carry the generic timeout text; otherwise "Plan timeout resolves live MCP requests by handoff state" applies.

#### Scenario: Plan times out
- **GIVEN** the owning workflow has no latched MCP uncertainty
- **WHEN** a plan exceeds the configured timeout
- **THEN** all running sub-agents are cancelled and the executor returns `success: false` and an `errors` list containing `Plan timeout exceeded (300s).`

### Requirement: Plan completion feeds back into conversation
After plan execution completes (success or failure), the results SHALL be appended to the ReAct conversation history as a single user message, enabling the LLM to continue or finish. When the owning workflow's MCP uncertainty is latched, the results SHALL still be recorded but the ReAct loop SHALL NOT make another model call and SHALL end with the fixed verify-before-retrying guidance.

#### Scenario: Plan results fed back
- **WHEN** a 3-step plan completes with results R1, R2, R3
- **THEN** a user message is appended: `{"role": "user", "content": "Plan execution results:\n{\"step1\": {...}, ...}"}`

#### Scenario: Uncertain plan does not continue the model
- **GIVEN** a plan step's MCP call settled as may have run
- **WHEN** the plan completes or fails
- **THEN** the plan results are recorded without another model call
- **AND** the turn ends with the fixed verify-before-retrying guidance
