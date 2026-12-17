# startup-warning-digest Specification

## Purpose
TBD — introduced by the improve-log-quality change.

## Requirements

### Requirement: Startup warnings and errors are collected

The application MUST count every WARNING and ERROR/CRITICAL record that reaches the root logger from the moment logging is configured until startup is complete, and MUST retain up to 200 of those records, already masked, for the digest. The `warnings` and `errors` counts on `BOOT_END` MUST equal the collected counts.

Feature: Startup warning digest

#### Scenario: Isolated component records are not collected
- **GIVEN** the graph-memory component logs a WARNING to its isolated log during startup
- **WHEN** startup completes
- **THEN** that WARNING is not counted in `BOOT_END` or the digest

#### Scenario: Collected text is masked
- **GIVEN** a startup WARNING whose message contains a `[secrets]` vault value of at least six characters
- **WHEN** the digest is built
- **THEN** the digest does not contain that value

### Requirement: Startup collection has a fixed window

This is the single definition of startup completion. In Telegram's post-initialisation startup is complete once bot-command registration was attempted and the startup notice flush has ended, normally or with an error, or after 30 seconds, whichever is first; the flush is never cancelled. Otherwise it is complete on exit when startup stops or fails before post-initialisation. Later records, including a still-running flush's, MUST NOT be counted.

Feature: Startup warning digest

#### Scenario: Warnings during Telegram post-initialisation are counted
- **GIVEN** Telegram is enabled and bot-command registration logs one WARNING during post-initialisation
- **AND** earlier initialisation logged one WARNING
- **WHEN** startup completes
- **THEN** `BOOT_END` carries `warnings = 2`

#### Scenario: Startup notice delivery warning is counted
- **GIVEN** a startup notice is queued and its delivery fails with a WARNING
- **WHEN** the notice flush finishes within 30 seconds
- **THEN** startup completes after the flush and `BOOT_END` counts that WARNING

#### Scenario: A stuck notice flush does not hold startup
- **GIVEN** the startup notice flush is still running after 30 seconds
- **WHEN** the bound is reached
- **THEN** startup completes and the flush keeps running
- **AND** a WARNING it logs afterwards is not counted

#### Scenario: Later warnings are not counted
- **GIVEN** startup completed with no warnings
- **WHEN** a WARNING is logged while handling the first user message
- **THEN** no startup digest is sent and `BOOT_END` still carries `warnings = 0`

### Requirement: Startup digest is delivered to authorized users

When startup collected at least one WARNING or ERROR and Telegram is enabled, the application MUST send one digest message to each authorized Telegram user. After delivery the application MUST log one INFO record stating the recipient count.

Feature: Startup warning digest
Rule: The operator learns about a degraded start in the chat they already use, and the log remains the full record.

#### Scenario: Clean startup sends nothing
- **GIVEN** startup logged no WARNING and no ERROR
- **WHEN** startup completes
- **THEN** no digest message is sent

#### Scenario: No authorized users
- **GIVEN** startup logged a WARNING and no Telegram user is authorized
- **WHEN** startup completes
- **THEN** no message is sent and an INFO record `startup digest not sent: no recipients` is stored

#### Scenario: Startup ends before Telegram post-initialisation
- **GIVEN** startup logged a WARNING
- **AND** startup stops or fails before Telegram's post-initialisation runs
- **WHEN** the application exits that startup
- **THEN** no digest is delivered and the WARNING remains in the log
- **AND** exactly one `BOOT_END` is stored, carrying `warnings = 1`

### Requirement: Startup digest text is grouped and bounded

The digest MUST start with the header `⚠️ Started with N warning(s), M error(s)`, followed by at most 10 lines that group the retained records by logger and message with a `×count` suffix (`×1` for a single occurrence), in order of first occurrence, each line at most 200 characters, then `…and K more (see logs)` when more groups exist.

Feature: Startup warning digest

#### Scenario: Digest with grouped warnings
- **GIVEN** startup logged the same MCP connection warning three times and one model catalog warning
- **WHEN** startup completes with two authorized users
- **THEN** each user receives a message with header `⚠️ Started with 4 warning(s), 0 error(s)`
- **AND** the message has one line for the MCP warning ending with `×3` followed by one line for the catalog warning ending with `×1`

#### Scenario: More than ten groups
- **GIVEN** startup logged 14 distinct warnings
- **WHEN** the digest is sent
- **THEN** it lists the first 10 groups followed by `…and 4 more (see logs)`

### Requirement: Startup digest delivery failures are isolated

A failure to deliver to one user MUST be logged as a WARNING and MUST NOT prevent delivery to the others; such WARNINGs are emitted after collection has closed and are not counted in the digest or `BOOT_END`.

Feature: Startup warning digest

#### Scenario: One recipient fails
- **GIVEN** two authorized users and sending to the first one fails
- **WHEN** the digest is delivered
- **THEN** the second user receives the digest
- **AND** a WARNING naming the delivery failure is stored
- **AND** `BOOT_END` does not count that WARNING
