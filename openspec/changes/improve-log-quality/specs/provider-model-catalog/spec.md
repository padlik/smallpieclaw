## ADDED Requirements

### Requirement: Failed provider refresh keeps the specific failure code

When bootstrap discovery or a `/models` refresh fails for a provider, the refresh report, the provider's stale state shown by `/models`, and the logged warning MUST carry the specific discovery failure code instead of collapsing it into `discovery_failed`. `discovery_failed` MUST be used only for failures that carry no discovery code.

Feature: Provider model catalog
Rule: The operator and the agent can tell an authentication failure from a timeout or a malformed response without reading code.

#### Scenario: Unclassified failure keeps the generic code
- **GIVEN** discovery fails with an error that carries no discovery code
- **WHEN** refresh runs
- **THEN** the refresh report carries `discovery_failed`
- **AND** the logged warning carries the exception class as `error_type`

### Requirement: Discovery failure codes are enumerated

The specific discovery failure code MUST be one of `provider_request_failed`, `authentication_required`, `invalid_endpoint`, `invalid_response`, `invalid_pagination`, `pagination_cycle`, `pagination_limit`, `discovery_timeout`, `duplicate_model`, `unsupported_adapter`, `clock_failed`, `invalid_connection`, `incomplete_inventory`, `invalid_inventory`, `credential_resolution_failed`.

Feature: Provider model catalog

#### Scenario: Timeout is reported specifically
- **GIVEN** the provider listing exceeds the discovery budget
- **WHEN** refresh runs
- **THEN** the refresh report and the logged warning carry `discovery_timeout`

### Requirement: Discovery failure warnings carry HTTP facts without payloads

When the failure came from an HTTP response, the logged warning MUST carry `http_status` and the cause class. Discovery MUST NOT log the exception message, the response body or the request URL.

Feature: Provider model catalog

#### Scenario: Authentication failure is reported specifically
- **GIVEN** the `openai` provider returns HTTP 401 to the model listing request
- **WHEN** startup discovery runs
- **THEN** a WARNING record is stored with `provider = "openai"`, `error_type = "provider_request_failed"` and `http_status = 401`
- **AND** the record contains no request URL and no response body
- **AND** `/models` shows the `openai` provider as stale with code `provider_request_failed`
