## ADDED Requirements

### Requirement: Scheduled MCP uncertainty is retained in the job execution record

A **scheduled run** SHALL own its MCP uncertainty state. When a call in the run settles as may have run, the run SHALL end without another model call, retry, or diagnostic, and its **job execution record** SHALL retain a failed terminal status with the fixed guidance "The MCP call may have run. Verify external state before trying again." without tool arguments or credentials.

#### Scenario: Scheduled call may have run
- **GIVEN** a scheduled run's MCP call settles as may have run
- **WHEN** the run ends
- **THEN** its job execution record shows a failure with the fixed guidance
- **AND** no further model call or retry occurs in that run

### Requirement: Scheduled MCP uncertainty keeps the existing notice policy

Delivery of a scheduled run's MCP uncertainty SHALL use the existing notice policy: `notify=false` suppression, deferred silent notices, and existing timeout-cancelled stale-notification suppression SHALL be unchanged.

#### Scenario: Muted job still retains uncertainty
- **GIVEN** a job has `notify=false`
- **WHEN** its run ends with MCP uncertainty
- **THEN** the record retains the guidance and no run-result notice is sent

#### Scenario: Timeout-cancelled run keeps notice suppression where it applies
- **GIVEN** a scheduler-origin timeout cancellation path exists and is classified as such
- **AND** it cancels a scheduled run after a call in that run may have run
- **WHEN** the run's record is written
- **THEN** the record retains the guidance and any existing stale-notification suppression still applies unchanged
- **AND** this scenario does not define or add a scheduler timeout path

### Requirement: Scheduled MCP uncertainty does not affect later triggers

Later triggers and next-run computation for the job SHALL be unaffected, and uncertainty SHALL NOT persist across runs or restarts.

#### Scenario: Next trigger is unaffected
- **GIVEN** a scheduled run ended with MCP uncertainty
- **WHEN** the job's next trigger fires
- **THEN** the run is admitted under existing policy with fresh uncertainty state
