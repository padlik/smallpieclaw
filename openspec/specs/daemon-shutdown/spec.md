# daemon-shutdown Specification

## Purpose
TBD - created by archiving change drain-workers-before-teardown. Update Purpose after archive.

## Requirements

### Requirement: Daemon stop closes work admission before waiting

On a graceful stop request the daemon SHALL close admission to new Telegram work, scheduled dispatch and supervised or plan work before waiting on any owner, and request cooperative cancellation of admitted work where supported. The request SHALL remain in effect through startup and shutdown. Work racing admission SHALL either be refused or be accounted for through cleanup. Unexpected polling exit SHALL initiate the same drain.

#### Scenario: An update is queued before graceful stop
- **GIVEN** Telegram has queued a new work-producing update and another turn has been handed to an executor
- **WHEN** the daemon accepts a graceful stop request before dispatching that update or starting that executor work
- **THEN** the queued update cannot start new work after admission has closed
- **AND** the admitted root turn observes cancellation even if its worker has not yet started

#### Scenario: A scheduled dispatch races graceful stop
- **WHEN** a cron, once, or `run_now` dispatch reaches admission concurrently with graceful stop
- **THEN** it is either refused or covered by the drain through its final cleanup and persistence

#### Scenario: Graceful stop arrives during startup
- **WHEN** the daemon receives a graceful stop request before Telegram polling is active
- **THEN** the request is not lost and the daemon does not begin accepting new work afterward

### Requirement: Worker completion gates dependent teardown

The daemon SHALL account for admitted Telegram, scheduler, supervisor and plan work through its last dependency use, including callbacks, persistence, rollback, and detached execution. A terminal display status or an expired per-turn wait SHALL NOT satisfy the daemon drain. The daemon SHALL NOT perform dependent teardown or release the PID lock while covered work is live.

#### Scenario: An active dispatcher finishes within the drain deadline
- **GIVEN** a scheduled dispatcher is still writing job state after handing off execution
- **WHEN** the daemon receives a graceful stop request and the dispatcher finishes within the deadline
- **THEN** conversation save, scratch removal and shared-service closure wait until the dispatcher returns

#### Scenario: Worker status is terminal while cleanup is running
- **GIVEN** a worker has published its result but is still closing or running its finish callback
- **WHEN** the daemon drains covered work
- **THEN** it retains the worker's dependencies and the PID lock until cleanup finishes

#### Scenario: A plan worker outlives its parent
- **GIVEN** a plan worker is still running after its parent has returned
- **WHEN** the daemon drains covered work
- **THEN** it waits for the worker's cleanup rather than treating parent completion as worker completion

### Requirement: Telegram transport outlives covered delivery

Telegram ingress SHALL stop first; its initialized transport SHALL remain usable through covered delivery, including sends already accepted. An unavailable transport SHALL refuse delivery without waiting on a stopped loop.

#### Scenario: A completion send remains in flight after ingress stops
- **GIVEN** Telegram ingress has stopped and a covered worker's completion send has been accepted
- **WHEN** the worker returns while the send is still in flight
- **THEN** the daemon keeps the transport running until the send resolves
- **AND** no new work is admitted through Telegram

#### Scenario: Telegram never became available
- **GIVEN** shutdown began during startup before the Telegram transport was usable
- **WHEN** a covered callback attempts delivery
- **THEN** delivery is refused without waiting on an unavailable loop

### Requirement: An overdue drain is reported once

The daemon SHALL report an overdue drain once when its internal deadline, measured from the stop request, passes while covered work is incomplete, including if handlers or cleanup callbacks are blocked. Repeated graceful stop requests SHALL NOT escalate, repeat the report, or repeat teardown.

#### Scenario: A blocked handler misses the drain deadline
- **GIVEN** an admitted handler remains blocked after shutdown begins
- **WHEN** the worker drain deadline passes and further graceful stop requests arrive
- **THEN** the daemon reports overdue once, without reporting successful shutdown
- **AND** the PID lock and shared dependencies remain available and no new work starts

### Requirement: An overdue drain does not force shutdown

After the deadline the daemon SHALL retain the PID lock and dependencies, keep admission closed and continue waiting. The daemon SHALL NOT force its own exit at the worker deadline; any hard stop is external and does not guarantee graceful cleanup or persistence.

#### Scenario: Overdue work finishes before the service manager stops the process
- **GIVEN** the daemon has reported overdue and has not been externally terminated
- **WHEN** all covered work finishes
- **THEN** the daemon resumes graceful teardown once, saving the current conversation and removing session scratch after the drain
- **AND** it drains logging last on the successful path

#### Scenario: The graph writer fails its separate stop step
- **GIVEN** the covered workers have drained and the graph writer remains live after its finite stop wait
- **WHEN** graph stop reports failure
- **THEN** the daemon follows the existing graph stop failure path, retaining its worker-used dependencies and not reporting success
- **AND** the covered-worker overdue policy does not extend the graph writer's finite stop
