# skill-activation Specification

## Purpose
TBD — created by archiving change add-dedicated-skill-loading.

## Requirements

### Requirement: skill_load resolves skills by exact registry ID

`skill_load(id)` SHALL resolve `id` only by exact lookup of the `SkillRegistry` name, with no case-folding, fuzzy, path or text matching. An unknown or empty ID SHALL return a refused result listing the available IDs, with no file access, confirmation or activation.

Feature: Skill activation
Rule: Activation is by exact ID only.

#### Scenario: Unknown ID is refused without side effects
- **GIVEN** the registry contains `deploy` and `review`
- **WHEN** the model calls `skill_load` with `id = "Deploy"`
- **THEN** the result is refused and lists `deploy` and `review`
- **AND** no file is read, no confirmation is requested and no activation is recorded

#### Scenario: Non-string ID is refused
- **GIVEN** the registry contains `deploy`
- **WHEN** the model calls `skill_load` with `id = 42` or with no `id`
- **THEN** the result is refused as an invalid argument with no file access, confirmation or activation

#### Scenario: Unknown-ID refusal is logged as an ordinary refused call
- **GIVEN** the registry has no `ghost` skill
- **WHEN** the model calls `skill_load("ghost")`
- **THEN** the call's TOOL_START is closed at dispatch by its ordinary refused completion record, and no deferred span remains open

### Requirement: Known-ID dispatch is deferred without I/O

For a known ID, dispatch SHALL perform no path-policy check, confirmation or file read. The result SHALL be resolved before the next model request. The inactivity nudge leaves it pending; an exit before resolution finalizes it under the exit-cleanup requirement. A first load SHALL produce an activation header naming the skill and the call, followed by the full path-substituted body.

Feature: Skill activation
Rule: Dispatch only records the request.

#### Scenario: Known ID dispatch performs no I/O
- **GIVEN** the registry contains `deploy`
- **WHEN** the model calls `skill_load` with `id = "deploy"`
- **THEN** no path-policy check, confirmation or file read happens during that dispatch
- **AND** the result is resolved before the next model request

#### Scenario: Inactivity nudge carries a pending result to the next request
- **GIVEN** a pending `skill_load` result and an inactivity nudge that ends the step without a model request
- **WHEN** the next step prepares its model request
- **THEN** the result is still pending until that step resolves it, and the nudge does not finalize it

#### Scenario: Pending placeholder keeps native pairing
- **GIVEN** a native run that dispatched `skill_load("deploy")` with call ID `c1`
- **WHEN** the placeholder is recorded and later resolved
- **THEN** history holds one assistant `tool_calls` entry `c1` followed by one `tool` result for `c1`, and only that result's content changes

#### Scenario: First load returns the full body
- **GIVEN** `deploy` has no activation in the current run
- **WHEN** its pending result is resolved and authorization passes
- **THEN** the result holds an activation header naming `deploy` and the call, then the full path-substituted SKILL.md body

### Requirement: Full loads apply existing read policy

A full load SHALL authorize the realpath of the registered SKILL.md for `read` exactly as `file_read` does and never widens it. A missing path policy refuses, a prohibited path refuses, and an allowed path proceeds. An unrecognised path proceeds on a covering `skill_load` grant, otherwise it requires confirmation. A refused or failed load records no activation.

Feature: Skill activation
Rule: skill_load never widens read authorization.

#### Scenario: Missing path policy refuses
- **GIVEN** no path policy is configured
- **WHEN** a full load is attempted
- **THEN** the result is a refusal, no file is read and no activation is recorded

#### Scenario: Prohibited skill path refuses
- **GIVEN** the SKILL.md realpath classifies as prohibited
- **WHEN** a full load is attempted
- **THEN** the result is a permission refusal and no file is read

#### Scenario: Covering skill_load grant proceeds without confirmation
- **GIVEN** a non-scheduled run, an unrecognised SKILL.md realpath and a `skill_load` grant covering its directory
- **WHEN** a full load is attempted
- **THEN** the body is read without confirmation

#### Scenario: Grant directory is the realpath's parent
- **GIVEN** registered skill path `/abs/skills/team/SKILL.md` whose realpath is `/data/real/team/SKILL.md`
- **WHEN** a full load is checked against grants or records a grant
- **THEN** the grant directory used is `/data/real/team`

#### Scenario: Allowed skill path proceeds without confirmation
- **GIVEN** the SKILL.md realpath classifies as allowed
- **WHEN** a full load is attempted
- **THEN** the body is read without confirmation

### Requirement: Confirmation and grants use the existing lifecycle

Confirmation for `skill_load` SHALL use the existing approval-grants lifecycle, with headless and scheduled behaviour identical to `file_read`. Approval records a prompt- or session-lifetime grant for `dirname(realpath(SKILL.md))`. A turn-owned child's prompt grant expires when that child run completes. Grants are keyed `skill_load` and never cross-match `file_read`.

Feature: Skill activation
Rule: skill_load has its own grants under the shared lifecycle.

#### Scenario: Approval with Till /reset records a session grant
- **GIVEN** an interactive depth-0 run and an unrecognised SKILL.md realpath with no `skill_load` grant
- **WHEN** the operator presses Till /reset
- **THEN** the body is loaded and a session-lifetime `skill_load` grant is recorded for that directory

#### Scenario: Scheduled run is denied without grants or prompt
- **GIVEN** a scheduled run and an unrecognised SKILL.md realpath, even with a covering `skill_load` grant
- **WHEN** a full load is attempted
- **THEN** the load is denied as other scheduled confirmations are, without prompting

#### Scenario: Sub-agent uses the headless bridge
- **GIVEN** a sub-agent and an unrecognised SKILL.md realpath with no covering grant
- **WHEN** a full load is attempted
- **THEN** the operator is asked through the headless bridge and the load proceeds only on approval

#### Scenario: Child prompt grant expires at child run end
- **GIVEN** a turn-owned child approved a full load with Confirm (prompt lifetime)
- **WHEN** that child run completes and the operator turn then loads an unrecognised path in the same directory
- **THEN** confirmation is required because the child-scoped grant no longer applies

#### Scenario: file_read grants do not authorize skill_load
- **GIVEN** a standing `file_read` grant covers the skill directory and no `skill_load` grant exists
- **WHEN** a full load of an unrecognised skill path is attempted
- **THEN** confirmation is required

### Requirement: Operator denial has the same outcome as other tools

When the operator denies or a confirmation times out, the `skill_load` result SHALL be the same operator-cancelled outcome and run-control signal that any other confirmation-capable built-in produces on denial. No activation is recorded.

Feature: Skill activation
Rule: Denial parity with existing tools.

#### Scenario: Denial matches existing tool denial
- **GIVEN** a full load awaiting operator confirmation
- **WHEN** the operator denies
- **THEN** the result and run-control signal equal those of a denied `file_read` confirmation
- **AND** no activation is recorded

### Requirement: Activations are tied to one complete inserted result

An activation SHALL be recorded only after a complete full result is inserted into history, and SHALL be associated with that specific result message. Refused, denied, cancelled, failed or not-completed results record none. `file_read` output never creates, consumes or satisfies an activation.

Feature: Skill activation
Rule: Only a complete skill_load result activates.

#### Scenario: Activation is owned by the inserting run only
- **GIVEN** a sub-agent fully loaded `deploy`
- **WHEN** the parent run later calls `skill_load("deploy")`
- **THEN** the parent's result is a full load

#### Scenario: Denied load records no activation
- **GIVEN** a full load of `deploy` was denied
- **WHEN** a later `skill_load("deploy")` is resolved
- **THEN** it is treated as a first load

#### Scenario: file_read never counts as activation
- **GIVEN** the model read `deploy`'s SKILL.md with `file_read` and never called `skill_load`
- **WHEN** `skill_load("deploy")` is resolved
- **THEN** the result is a full load

### Requirement: Reuse returns a short result without I/O

A pending `skill_load` SHALL resolve to a short "already active" result only when a same-ID activation from this run is intact and a non-prompting re-check passes. The re-check passes for an allowed path, or for an unrecognised path in a non-scheduled run with a covering `skill_load` grant. A short result performs no file read or prompt. Otherwise a full load applies.

Feature: Skill activation
Rule: Reuse never weakens authorization.

#### Scenario: Intact activation yields a short result without file access
- **GIVEN** `deploy` was fully loaded earlier in the run, its result is unchanged in history and its path is allowed
- **WHEN** a later `skill_load("deploy")` is resolved
- **THEN** the result is the short "already active" text referencing the earlier call
- **AND** no file is read and no confirmation is requested

#### Scenario: Expired grant forces the full path
- **GIVEN** `deploy` was loaded under a prompt-lifetime `skill_load` grant that no longer applies
- **WHEN** a later `skill_load("deploy")` is resolved
- **THEN** reuse is not used and full-load authorization applies

### Requirement: Reuse is decided on the post-compaction request

The intact check SHALL run after the step's compaction. An activation is intact only if its result message survives unchanged both in native history and in its JSON-mode linearization, which is also used by the native-unsupported fallback. If not intact, the current result SHALL carry the full body.

Feature: Skill activation
Rule: Compaction or conversion can only demote reuse to a full load.

#### Scenario: Compaction summarizes the earlier activation
- **GIVEN** `deploy` was fully loaded and a pending `skill_load("deploy")` exists
- **WHEN** the step's compaction summarizes the message holding the earlier activation
- **THEN** the pending result carries the full body

#### Scenario: Activation survives native-to-JSON fallback
- **GIVEN** a native run in which `deploy` was fully loaded
- **WHEN** native tools are reported unsupported and history is linearized before the send
- **THEN** the activation remains intact and a later `skill_load("deploy")` resolves short when the re-check passes

#### Scenario: Short reuse in JSON mode
- **GIVEN** a JSON-mode run in which `deploy`'s full result is an unchanged plain message and its path is allowed
- **WHEN** a later `skill_load("deploy")` is resolved
- **THEN** the result is short

### Requirement: Pending results stay in the retained tail

Compaction SHALL leave its existing retained-tail rule unchanged. A pending result outside that tail SHALL be fully loaded before compaction, so no placeholder is ever summarized. A pending result inside the tail SHALL stay pending through compaction.

Feature: Skill activation
Rule: No compaction exception.

#### Scenario: Compaction never summarizes a placeholder
- **GIVEN** a pending `skill_load` result and a step whose compaction summarizes earlier history
- **WHEN** compaction runs
- **THEN** the summary input contains no placeholder

### Requirement: Pending results are never sent

Every pending result SHALL be resolved before the step's model request, so the request, its retries and its JSON fallback never carry a placeholder. Native call/result pairing SHALL be preserved.

Feature: Skill activation
Rule: Placeholders never reach a provider.

#### Scenario: Pending result resolved before the send
- **GIVEN** a pending `skill_load` result
- **WHEN** the next model request is sent, retried or converted to JSON mode
- **THEN** every outgoing request contains the resolved text and never the placeholder

### Requirement: Unresolved pending results are finalized on exit

On any exit before resolution (cancellation, request-preparation failure, LLM error recovery, operator stop, unexpected termination), each pending result SHALL be replaced with a fixed cancelled or not-completed text before any recovery checkpoint or conversation history is saved. No activation is recorded.

Feature: Skill activation
Rule: Placeholders are never persisted.

#### Scenario: Checkpoint after a preparation failure contains no placeholder
- **GIVEN** a pending `skill_load` result and an eligible retryable failure during request preparation
- **WHEN** a recovery checkpoint is saved
- **THEN** that call's result holds the not-completed text and the native call/result pair remains valid

#### Scenario: Cancellation finalizes the pending result
- **GIVEN** a pending `skill_load` result
- **WHEN** the run is cancelled before resolution
- **THEN** the result holds the cancelled text and no activation is recorded

### Requirement: Activation state is never persisted or restored

Activation records SHALL exist only in memory for one run and MUST NOT appear in model requests, recovery checkpoints or persisted history. A fresh run and `/resume` keep restored messages but have no active skills. Each sub-agent and plan step tracks its own activations.

Feature: Skill activation
Rule: Restored history is inert for activation.

#### Scenario: Resume starts without active skills
- **GIVEN** a checkpoint whose history contains a full `deploy` activation
- **WHEN** the run is resumed and the model calls `skill_load("deploy")`
- **THEN** the result is a full load

#### Scenario: Fresh run with persisted history
- **GIVEN** persisted chat history containing a full `deploy` activation from an earlier run
- **WHEN** a new run calls `skill_load("deploy")`
- **THEN** the result is a full load

#### Scenario: Plan step activation is independent
- **GIVEN** the parent run has `deploy` active
- **WHEN** a plan step calls `skill_load("deploy")`
- **THEN** the plan step's result is a full load

#### Scenario: Sub-agent activation is independent
- **GIVEN** the parent run has `deploy` active
- **WHEN** a sub-agent calls `skill_load("deploy")`
- **THEN** the sub-agent's result is a full load

### Requirement: Each skill_load call has one lifecycle span

A `skill_load` call SHALL emit TOOL_START at dispatch and close it once with that record's `call_id`, `step` and run identity. Denial, timeout, run cancellation and operator stop close it with a cancelled TOOL_END (`cancelled = true`, `exit_code = -1`, `dur_ms` from deferral). Other incomplete or failed results close it with TOOL_FAILED (`dur_ms`, `exit_code`, `error_type`, `err`).

Feature: Skill activation
Rule: One call, one span, existing structured-event-logging fields.

#### Scenario: Short reuse closes its span once
- **GIVEN** a `skill_load` dispatched at step 3 that later resolves short
- **WHEN** resolution completes
- **THEN** one TOOL_END carrying step 3's `call_id` and `step` is recorded and the tool is counted once

#### Scenario: Operator denial closes with the cancelled TOOL_END
- **GIVEN** a full load awaiting confirmation
- **WHEN** the operator denies
- **THEN** one TOOL_END with `cancelled = true`, `exit_code = -1` and `dur_ms` from deferral closes the dispatch span

#### Scenario: Run cancellation closes with the cancelled TOOL_END
- **GIVEN** a pending `skill_load` dispatched at step 2
- **WHEN** the run is cancelled before resolution
- **THEN** one TOOL_END with step 2's `call_id`, `cancelled = true`, `exit_code = -1` and `dur_ms` from deferral closes the span
- **AND** no TOOL_FAILED is recorded for that call

#### Scenario: Non-cancelled incomplete load closes as failed
- **GIVEN** a pending `skill_load` finalized as not completed because request preparation failed
- **WHEN** finalization runs
- **THEN** one TOOL_FAILED with `dur_ms`, `exit_code`, `error_type` and a non-empty `err` closes the dispatch span

### Requirement: Skill prompt guidance points to skill_load

The AVAILABLE SKILLS prompt section SHALL list each skill's ID and description and instruct activation with `skill_load(id)`. It SHALL NOT instruct reading SKILL.md via `file_read` to activate a skill. `file_read` behaviour is unchanged.

Feature: Skill activation
Rule: Only guidance text changes.

#### Scenario: Prompt lists IDs and skill_load guidance
- **GIVEN** the registry contains `deploy` with a description
- **WHEN** the system prompt is assembled
- **THEN** the skills section lists `deploy` with its description and instructs activation via `skill_load(id)`
- **AND** it does not instruct reading SKILL.md via `file_read` to activate a skill
