## MODIFIED Requirements

### Requirement: /resume command for eligible checkpoint recovery

The system SHALL provide `/resume` for eligible main-agent checkpoints only. The controller/recovery layer SHALL own eligibility and reject a valid checkpoint marked `error_info.retryable=false` before manual retry authorization or any send; Telegram SHALL apply the same rule for presentation only. `/resume` and `/resume N` SHALL use one filtered, newest-first, contiguously numbered list. Resume SHALL NOT delete ineligible files.

#### Scenario: /resume with single checkpoint resumes immediately
- **GIVEN** one eligible checkpoint from a prior timeout exists and the Telegram session is idle
- **WHEN** the operator runs `/resume`
- **THEN** Telegram reserves the session and displays "💾 Resuming: {goal} (step {N}/{max})"
- **AND** the controller loads that checkpoint's saved state under existing validation rules

#### Scenario: /resume with multiple checkpoints lists them
- **WHEN** `/resume` finds multiple eligible checkpoints
- **THEN** it lists goal, step/max, error type and age with contiguous numbers
- **AND** it prompts the operator to use `/resume N`
- **AND** the newest eligible checkpoint is listed first

#### Scenario: /resume N selects a specific checkpoint
- **GIVEN** newest-to-oldest files contain retryable A, non-retryable B, retryable C
- **WHEN** `/resume` lists them and the operator selects `/resume 2`
- **THEN** only A and C are numbered and C is selected
- **AND** B remains unchanged on disk

#### Scenario: /resume with no checkpoints informs the user
- **WHEN** there are no eligible checkpoints, including when only non-retryable files exist
- **THEN** `/resume` reports "No unfinished runs to resume."

#### Scenario: /resume while agent is busy is rejected
- **GIVEN** the Telegram session is reserved by the same sender or another authorized alias, including during resume setup
- **WHEN** the operator invokes `/resume` or `/resume N`
- **THEN** the response says "⚠️ Agent is currently running. Wait for it to finish or /stop it first."
- **AND** the second request is not announced, dispatched, or deferred and does not replace an already deferred message

#### Scenario: /resume preserves corrupted checkpoint files
- **GIVEN** a checkpoint has invalid JSON or missing required fields
- **WHEN** existing corrupted-checkpoint handling runs
- **THEN** enumeration skips files it cannot parse or validate, and an explicit resume attempt is refused under existing validation/ownership rules
- **AND** the corrupted file remains unchanged on disk, without automatic deletion
- **AND** remaining valid eligible checkpoints are available

#### Scenario: /resume refuses non-retryable checkpoint
- **WHEN** any frontend or direct controller caller explicitly attempts a non-retryable checkpoint
- **THEN** controller/recovery rejects it with fixed guidance before authorization or sending
- **AND** the checkpoint remains unchanged
- **AND** no deletion action is offered

#### Scenario: Legacy checkpoint omits retryability
- **WHEN** an otherwise valid older checkpoint omits `error_info.retryable`
- **THEN** it remains eligible subject to existing resume validation

#### Scenario: /resume is main-agent only
- **WHEN** `/resume` enumerates checkpoints
- **THEN** only eligible main-agent checkpoints are available, never sub-agent checkpoints

#### Scenario: Resumed run reuses the checkpoint's trace_id
- **GIVEN** an eligible checkpoint has trace `r-a1b2c3d4`
- **WHEN** its resumed run succeeds
- **THEN** it uses that trace for correlation and retires that checkpoint under existing ownership rules
- **AND** it continues the stored attempt state without refilling the automatic budget or replaying completed tools

#### Scenario: Active model differs from checkpoint model
- **GIVEN** an eligible checkpoint created with `a/model` and active selection `b/model`
- **WHEN** `/resume` admits the saved task
- **THEN** it continues on `b/model` without requiring `a/model` to remain configured or callable
- **AND** saved messages, completed results and loop position are restored without executing prior tools

#### Scenario: No active model can be admitted
- **GIVEN** an eligible checkpoint and an unset or inadmissible active selection
- **WHEN** `/resume` is attempted
- **THEN** actionable selection/configuration guidance is returned without a provider send
- **AND** the checkpoint bytes remain unchanged

## ADDED Requirements

### Requirement: Resume preserves saved execution state on the active model

Each resumed execution SHALL admit the current active model once, preserving the saved state and historical identity without requiring model equality. Resume SHALL NOT refill the automatic budget or replay completed tools. An unavailable or inadmissible active model SHALL cause actionable local failure without sending or changing the checkpoint.

#### Scenario: Continued execution uses one model admission
- **GIVEN** a selected checkpoint records previous attempts and completed tool results
- **WHEN** the controller continues that checkpoint on the active model
- **THEN** it admits the active model once for that execution and carries forward the recorded attempts and results

### Requirement: Telegram resume reserves the shared session before announcing

Telegram SHALL bind the selected checkpoint reference to that request through dispatch. Telegram SHALL reserve the shared interactive session before announcing “Resuming.” The announcement SHALL indicate Telegram admission only, not checkpoint validation or model admission. Busy resume requests SHALL be refused without deferral.

#### Scenario: Telegram announcement precedes controller admission
- **GIVEN** the session is idle and the operator selects an eligible checkpoint
- **WHEN** Telegram announces “Resuming”
- **THEN** it already holds the session and retains the selected checkpoint reference for that request
- **AND** the announcement does not indicate that the controller accepted the checkpoint or admitted a model

### Requirement: Failed Telegram resume never starts a fresh prompt

Failure of either pre-dispatch reply SHALL release the session without dispatching work, modifying the checkpoint, or assigning the reference to another request. A controller refusal SHALL report the existing recovery failure or model-selection guidance without starting the saved goal as a fresh prompt.

#### Scenario: Failed pre-dispatch reply leaves the checkpoint available
- **GIVEN** an eligible checkpoint was selected and Telegram reserved the session
- **WHEN** sending either “Resuming” or “Processing” fails before dispatch
- **THEN** the checkpoint bytes are unchanged and no agent work is started for that request
- **AND** the session is released so the next ordinary prompt can run as fresh work without the selected checkpoint

#### Scenario: A selected checkpoint is no longer available at admission
- **GIVEN** Telegram reserved the session for an eligible selected checkpoint
- **WHEN** that checkpoint is no longer available when the controller loads it
- **THEN** Telegram presents the existing recovery refusal without running the saved goal or sending it to the provider as a fresh prompt
