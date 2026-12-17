# log-error-cause-capture Specification

## Purpose
TBD — introduced by the improve-log-quality change.

## Requirements

### Requirement: Failure records carry a classified cause

Every failure record — TOOL_FAILED, LLM_FAILED, and every WARNING or ERROR record emitted for a handled failure — MUST carry `error_type` and, when an HTTP status is known, `http_status`.

Feature: Log error cause capture
Rule: A reader can group, count and filter failures by cause with an equality predicate, without parsing message text.

#### Scenario: Grouping failures by cause
- **GIVEN** the store holds TOOL_FAILED records for the last day
- **WHEN** a reader groups them by `error_type`
- **THEN** every TOOL_FAILED record falls in a non-NULL group

### Requirement: Failure cause fields are derived in a fixed order

`error_type` MUST be determined as follows: a failed result's non-empty `error_type`; otherwise an exception's `code` attribute when it is a lowercase snake_case string; otherwise the exception class name; a failed result without any `error_type` is `tool_error`. `http_status` MUST come from the result's `http_status`, the exception's `http_status`, or the exception's `response.status_code`, in that order.

Feature: Log error cause capture

#### Scenario: Error code from an application exception
- **GIVEN** a provider's model list request is answered with HTTP status 401 and model discovery raises its error with code `provider_request_failed`
- **WHEN** the failure is logged
- **THEN** the record carries `error_type = "provider_request_failed"` and `http_status = 401`

#### Scenario: Error code without an HTTP status
- **GIVEN** model discovery for a provider that needs an API key fails before any request with code `authentication_required`
- **WHEN** the failure is logged
- **THEN** the record carries `error_type = "authentication_required"` and no `http_status`

#### Scenario: HTTP library exception
- **GIVEN** an LLM request raises an HTTP status exception whose response status is 429
- **WHEN** the LLM_FAILED record is written
- **THEN** it carries `error_type` equal to the exception class name and `http_status = 429`

#### Scenario: Failed tool result with its own error type
- **GIVEN** a built-in tool returns a failed result with `error_type = "config_error"`
- **WHEN** the TOOL_FAILED record is written
- **THEN** it carries `error_type = "config_error"`

#### Scenario: Failed tool result without an error type
- **GIVEN** a built-in tool returns a failed result without `error_type`
- **WHEN** the TOOL_FAILED record is written
- **THEN** it carries `error_type = "tool_error"`

#### Scenario: Class-free sites override the derivation order
- **GIVEN** a failure at one of the two sites of "Class-free failure sites carry a fixed cause"
- **WHEN** the failure is logged
- **THEN** that requirement overrides this derivation order and the record carries the site's fixed `error_type`

### Requirement: A specific failure code is never collapsed silently

When a component converts a failure into a more generic code or exception, it MUST first log a WARNING record that carries the specific `error_type`, the `http_status` when known, and the cause; or it MUST preserve the specific code in the converted failure. A component MUST NOT replace a specific failure code with a generic one without either.

Feature: Log error cause capture

#### Scenario: Discovery failure keeps its cause in the log
- **GIVEN** a provider's model list request fails with HTTP 401
- **WHEN** model discovery converts the failure into its own error
- **THEN** a WARNING `Model discovery request failed` is stored before the conversion, carrying `provider`, `error_type`, `http_status = 401`, `cause` (the exception class name) and the HTTP reason phrase
- **AND** the record contains neither the exception message nor the request URL

#### Scenario: Startup catalog warning names the specific code
- **GIVEN** the model catalog refresh for provider `openai` fails at startup with code `provider_request_failed` and HTTP status 401
- **WHEN** the startup warning is logged
- **THEN** the warning carries `provider = "openai"`, `error_type = "provider_request_failed"` and `http_status = 401`

#### Scenario: Investigating a provider list failure from the log alone
- **GIVEN** the operator reports "OpenAI provider models list is not loaded"
- **WHEN** a reader selects WARNING records of the latest `boot_id` with `provider = "openai"`
- **THEN** the selected records state the failure code and HTTP status of the failed refresh

### Requirement: Handled failures that continue work are explained

When a component catches a failure and continues (skips an item, falls back, retries later), it MUST log a WARNING or ERROR record that carries `error_type` and the failure message, unless the component's contract forbids retaining the message, in which case it MUST carry `error_type`, `http_status` when known, and the cause class. Facts about the failure (identifiers, counts, statuses) MUST be separate fields, not only text inside `msg`.

Feature: Log error cause capture

#### Scenario: Scheduler registration failure
- **GIVEN** a scheduled job `nightly` whose cron expression is invalid
- **WHEN** the scheduler skips the job at registration
- **THEN** a WARNING carries `job = "nightly"`, `error_type`, and the parser's error message in `err`

#### Scenario: Compaction failure
- **GIVEN** automatic compaction fails because the summary request raised an error
- **WHEN** the run continues with the original history
- **THEN** a WARNING carries `error_type` and the failure message in `err`

#### Scenario: Message withheld where the contract forbids it
- **GIVEN** a component whose contract forbids retaining an HTTP exception's message
- **WHEN** it logs a handled failure
- **THEN** the record carries `error_type`, `http_status` and the cause class, and no exception message

#### Scenario: Class-free sites override the withheld-message cause rule
- **GIVEN** a handled failure at one of the two sites of "Class-free failure sites carry a fixed cause"
- **WHEN** it is logged without the message
- **THEN** that requirement overrides the cause-class rule and the record carries no cause class or `http_status`

### Requirement: Class-free failure sites carry a fixed cause

A site whose contract forbids logging anything derived from the exception MUST log a fixed `error_type` and no message, class, `http_status` or traceback. This overrides "Failure cause fields are derived in a fixed order" and the withheld-message cause rule of "Handled failures that continue work are explained" for exactly two sites: a scheduled-job spawn exception (`launch_failed`) and a Telegram `/models` refresh exception (`catalog_refresh_failed`).

Feature: Log error cause capture

#### Scenario: Class-free spawn failure carries a fixed cause
- **GIVEN** the scheduler's spawn call for job `nightly` raises an unexpected exception
- **WHEN** the scheduler logs the handled failure
- **THEN** an ERROR carries `job = "nightly"` and `error_type = "launch_failed"`
- **AND** it carries no exception message, class or traceback

#### Scenario: Unexpected /models refresh exception carries a fixed cause
- **GIVEN** the model registry's refresh raises an unexpected exception during `/models`
- **WHEN** the handler logs the handled failure and shows the last known catalog
- **THEN** a WARNING carries `error_type = "catalog_refresh_failed"` and no exception message or class

### Requirement: Class-only records name the cause class

Where a record withholds the message and its `error_type` is a code rather than the exception class name, the record MUST carry the exception class as `cause`.

Feature: Log error cause capture

#### Scenario: Registry code with a different class
- **GIVEN** a Telegram handler catches a model registry error with code `credential_resolution_failed`
- **WHEN** it logs the handled failure without the message
- **THEN** the record carries `error_type = "credential_resolution_failed"` and `cause = "ModelRegistryError"`

### Requirement: Steps that end without an accepted action are recorded

When a ReAct step ends without an accepted action, the loop MUST log a WARNING `Step ended without an accepted action` carrying `step` and `reason`, where `reason` is one of `unparseable_response`, `rejected_action` or `empty_response`.

Feature: Log error cause capture
Rule: Unproductive steps remain visible at the default INFO level although step boundary events are DEBUG.

#### Scenario: Unparseable model reply
- **GIVEN** the model replies at step 3 with text that contains no parseable action
- **WHEN** the loop handles the reply
- **THEN** a WARNING is stored with `step = 3` and `reason = "unparseable_response"`

#### Scenario: Empty model reply
- **GIVEN** the model returns an empty reply at step 5
- **WHEN** the loop handles the reply
- **THEN** a WARNING is stored with `step = 5` and `reason = "empty_response"`

#### Scenario: Rejected action
- **GIVEN** the model replies at step 6 with a parseable action that the loop rejects without executing it
- **WHEN** the loop handles the reply
- **THEN** a WARNING is stored with `step = 6` and `reason = "rejected_action"`
