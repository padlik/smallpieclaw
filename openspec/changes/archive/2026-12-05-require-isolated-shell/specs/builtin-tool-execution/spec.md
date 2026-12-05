## REMOVED Requirements

### Requirement: Dangerous and sensitive tools gate through two-phase confirmation

**Reason:** The old contract requires a shell confirmation fallback when nsjail is inactive.

**Migration:** See "Dangerous and sensitive tools gate without overriding isolation"; retain confirmation for eligible calls and refuse unavailable shell calls.

## ADDED Requirements

### Requirement: Dangerous and sensitive tools gate without overriding isolation

A built-in call that requires confirmation MUST NOT perform its effect until approved. In interactive mode the first phase MUST stage a token and request confirmation; the second MUST execute only with approval and continued eligibility. Each tool's capability owns its confirmation criteria. Approval MUST NOT override shell isolation.

#### Scenario: Interactive confirmation is staged before any effect
- **GIVEN** a caller at interactive depth invokes a confirmation-capable built-in that requires confirmation
- **WHEN** `execute` is called
- **THEN** the result indicates `requires_confirmation = True` with a confirmation token
- **AND** the tool's effect has not yet been performed

#### Scenario: Confirming a staged token performs the effect
- **GIVEN** a staged confirmation token from a prior `execute` and the operation remains eligible
- **WHEN** the caller calls `confirm` with that token
- **THEN** the staged operation executes and returns its normal result

#### Scenario: Cancelling a staged token performs no effect
- **GIVEN** a staged confirmation token from a prior `execute`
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
- **THEN** exactly eight built-ins gate: `shell`, `file_read`, `file_write`, `file_patch`, `file_diff`, `file_send`, `memory_graph_store`, and `secret_get`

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
