## ADDED Requirements

### Requirement: MCP tool calls are admitted within a finite local budget

The system SHALL take a nonblocking, finite per-server reservation before posting an application-managed MCP tool call to the MCP event loop. Outstanding callbacks, queued requests, and active local SDK calls SHALL count against the reservation until each is locally retired; a caller timeout SHALL NOT free capacity early. Each reservation SHALL be returned exactly once, including on scheduling failure, skipped work, and session teardown.

#### Scenario: Full capacity refuses promptly without dispatch
- **GIVEN** a server's local reservation capacity is fully held
- **WHEN** another tool call for that server is requested
- **THEN** the call fails promptly as not dispatched with a capacity reason
- **AND** no SDK call is made for it

#### Scenario: Timed-out caller does not release held capacity
- **GIVEN** a caller's budget expires while its request is still queued or active in the SDK
- **WHEN** a new request arrives for the same server
- **THEN** the expired request's reservation remains held until that request is locally retired
- **AND** after retirement the reservation is reusable exactly once

### Requirement: MCP tool calls share one local deadline

One monotonic budget, started at request entry from the existing server timeout, SHALL cover queueing, SDK handoff, and the local result wait. No new configuration setting is introduced.

#### Scenario: Expired queued work never starts
- **GIVEN** a request is queued behind a slow call on the same server
- **WHEN** its budget expires or its owner cancels before SDK handoff
- **THEN** the request is withdrawn and reported as not dispatched
- **AND** the per-server worker never hands it to the SDK

### Requirement: MCP tool outcomes reflect the SDK handoff boundary

Withdrawal and SDK handoff SHALL be decided atomically against the current deadline, cancellation, and admission state; a request SHALL complete exactly one of them. Every request SHALL settle once: **not dispatched** (with reason) when it never reached the SDK; the definitive tool reply, including an explicit tool error, when that reply wins; otherwise **may have run**. A late completion SHALL NOT replace a settled outcome.

#### Scenario: Definitive reply is reported normally
- **GIVEN** a request was handed to the SDK
- **WHEN** a tool reply or explicit tool error arrives before the budget expires
- **THEN** the reply is reported with existing handling

#### Scenario: Deadline after handoff yields may-have-run
- **GIVEN** a request was handed to the SDK
- **WHEN** the budget expires, the owner cancels, the session closes, or the SDK fails without a definitive tool reply
- **THEN** the outcome is may have run
- **AND** the request is not retried by the wrapper

#### Scenario: Late reply does not overwrite settlement
- **GIVEN** a dispatched request has settled as may have run
- **WHEN** the SDK later returns a reply
- **THEN** the settled outcome is unchanged and the reply is not delivered as a new result

### Requirement: MCP session closure and outcome claims stay truthful

Session closure SHALL close admission before retiring pending work and SHALL NOT report a dispatched request as refused. The system SHALL NOT claim remote cancellation, rollback, wire-level deadlines, or exactly-once execution, and SHALL NOT replay a request.

#### Scenario: Closure races handoff in either order
- **GIVEN** a request is at the handoff point while its session is disabled or replaced
- **WHEN** closure wins before handoff
- **THEN** the request is not dispatched
- **BUT WHEN** handoff wins before closure
- **THEN** the request settles as may have run unless a definitive reply wins

### Requirement: MCP request outcomes preserve authorization guidance

Bounding and classification SHALL preserve existing OAuth status handling, the existing proactive OAuth probe, noninteractive handling of established sessions, and `/mcp auth` guidance. An authorization requirement detected before handoff SHALL be not dispatched with existing guidance; an authorization failure after handoff without a definitive reply SHALL be may have run and SHALL keep both the `needs_auth` status and guidance without weakening the may-have-run stop.

#### Scenario: Authorization required before dispatch
- **GIVEN** an OAuth-protected server needs authorization
- **WHEN** a tool call is requested
- **THEN** it is not dispatched and the existing `/mcp auth` guidance is returned

#### Scenario: Authorization failure after dispatch
- **GIVEN** a request was handed to the SDK
- **WHEN** the session ends for an authorization failure without a definitive reply
- **THEN** the server is reported as `needs_auth` with existing guidance
- **AND** the outcome remains may have run
