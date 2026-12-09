# execution-planning Specification

## Purpose
Define DAG-based execution plans emitted by the ReAct loop.

## Requirements

### Requirement: Plan action in ReAct loop
The ReAct loop SHALL accept `"plan"` as a valid action type. The LLM emits a JSON `ExecutionPlan` describing a DAG of tool calls with dependencies.

#### Scenario: Agent emits plan
- **WHEN** the LLM responds with `{"action": "plan", "plan": {"description": "...", "steps": [...]}}`
- **THEN** the executor validates the plan structure, topologically sorts the DAG, and begins execution

### Requirement: ExecutionPlan DAG structure
An `ExecutionPlan` SHALL contain: `description` (string), `steps` (array of objects). Each step SHALL have: `id` (string), `tool` (string), `args` (object), `depends_on` (array of step IDs, default empty).

#### Scenario: Valid plan with dependencies
- **WHEN** a plan has steps A (depends_on: []), B (depends_on: ["A"]), C (depends_on: ["A"])
- **THEN** A runs first; B and C run in parallel after A completes

### Requirement: Parallel execution of independent steps
The executor SHALL run steps with no unresolved dependencies concurrently, spawning sub-agents for each step. The parent agent blocks until all parallel steps complete.

#### Scenario: Three independent steps
- **WHEN** a plan has three steps with empty `depends_on`
- **THEN** all three are spawned as sub-agents simultaneously and the parent waits for all results

### Requirement: Sequential execution of dependent steps
Steps with `depends_on` SHALL wait until all referenced steps complete successfully before starting. If any dependency fails, the dependent step is marked failed and skipped.

#### Scenario: Dependent step waits
- **WHEN** step B depends on step A, and A takes 5 seconds
- **THEN** B does not start until A completes, and receives A's result in its context

### Requirement: Result templating
The executor SHALL support `{{step_id}}` placeholders in step `args`. Before executing a step, these placeholders are replaced with the JSON-serialized results of the referenced steps.

#### Scenario: Result passed to synthesis step
- **WHEN** step `report` has args `{"task": "Synthesize: {{cpu}} {{memory}}"}`
- **THEN** the `cpu` and `memory` step results are injected into the task string before spawning the sub-agent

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

### Requirement: Plan sub-agent registry visibility
Execution-plan sub-agents SHALL be visible in the global running-agent registry while preserving plan execution semantics.

#### Scenario: Plan step appears while running
- **GIVEN** an execution plan starts a normal sub-agent step
- **WHEN** the step is running
- **THEN** an active registry record exists for that step with source `plan-step`
- **AND** the record is visible in `/agents`
- **AND** the record does not count against the global `max_subagents` capacity guard

#### Scenario: Diagnostic agent appears while running
- **GIVEN** plan recovery or diagnostics starts an internal diagnostic sub-agent
- **WHEN** the diagnostic agent is running
- **THEN** an active registry record exists for that diagnostic run with source `diagnostic`
- **AND** the record is visible in `/agents`
- **AND** the record does not count against the global `max_subagents` capacity guard

#### Scenario: Plan semantics are preserved
- **GIVEN** plan-step and diagnostic records are visible in the global registry
- **WHEN** the plan completes, fails, retries, times out, or is cancelled
- **THEN** existing DAG dependency, retry, diagnostic, timeout, and result aggregation behavior remains compatible
- **AND** registry records are removed when their corresponding runner is no longer active

### Requirement: Plan agents use runtime construction
Plan-step and diagnostic sub-agent runs SHALL use the shared runtime construction boundary while preserving execution-plan orchestration behavior.

#### Scenario: Plan-step construction uses runtime
- **GIVEN** an execution plan starts a normal sub-agent step
- **WHEN** the step runner is constructed
- **THEN** construction flows through the runtime profile for plan-step agents
- **AND** existing DAG dependency, parallelism, cancellation, timeout, registry visibility, and result aggregation behavior remain compatible

#### Scenario: Diagnostic construction uses runtime
- **GIVEN** plan recovery or diagnostics starts an internal diagnostic sub-agent
- **WHEN** the diagnostic runner is constructed
- **THEN** construction flows through the runtime profile for diagnostic agents
- **AND** existing diagnostic error handling, cleanup, visibility, and recovery behavior remain compatible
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
