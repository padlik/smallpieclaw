## ADDED Requirements

### Requirement: Turn-owned child MCP uncertainty reaches its operator turn

A **turn-owned child** SHALL share its **operator turn**'s MCP uncertainty state. A may-have-run outcome in the child SHALL latch the turn's state before the child's result is published. A **scheduled run** SHALL have its own state and SHALL NOT latch or inherit an operator turn's state.

#### Scenario: Child may-have-run reaches its turn
- **GIVEN** a turn-owned child's MCP call settles as may have run
- **WHEN** the child returns to its operator turn
- **THEN** the turn makes no further model call, retry, or diagnostic and ends with the fixed guidance

### Requirement: Supervised timeout resolves the child's live MCP requests

When an existing timeout cancels or abandons a turn-owned child, the child's live MCP requests SHALL be resolved against their handoff state before the turn emits its terminal result: undispatched requests are withdrawn and unresolved dispatched requests latch uncertainty. Ending a wait without cancelling or abandoning the child, including a timeout with `cancel_on_timeout=false`, SHALL NOT change request state.

#### Scenario: Poll-only wait leaves requests unchanged
- **GIVEN** a turn-owned child has a live MCP request
- **WHEN** the turn's wait only polls without cancelling or abandoning the child
- **THEN** the request's state is unchanged

#### Scenario: Timeout before dispatch keeps existing behavior
- **GIVEN** the operator turn has no latched MCP uncertainty
- **AND** a turn-owned child's MCP call is still queued
- **WHEN** the turn's wait times out and cancels the child
- **THEN** the call is withdrawn without dispatch and existing timeout handling applies

### Requirement: Supervised timeout reports uncertainty only when latched

When an existing wait times out, whether or not the child is cancelled or abandoned, if the turn's uncertainty is already latched, the turn SHALL end with the fixed verify-before-retrying guidance; otherwise existing timeout handling SHALL apply unchanged. Existing cancellation, ownership, drain, and notification rules, including timeout cancellation without an independent completion notice, SHALL be preserved.

#### Scenario: Timeout abandons a child with a dispatched call
- **GIVEN** a turn-owned child has handed an MCP call to the SDK without a definitive reply
- **WHEN** the turn's wait times out and `cancel_on_timeout` cancels the child
- **THEN** the turn ends with the fixed guidance rather than generic timeout text
- **AND** the child sends no independent completion notice
