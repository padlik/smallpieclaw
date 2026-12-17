## ADDED Requirements

### Requirement: Introspection activity is distinguishable in the log

Every record emitted while `log_query` or `log_detail` executes — including their TOOL_START, TOOL_END and TOOL_FAILED records and any record emitted by their handlers — MUST carry `introspection = 1`.

Feature: Runtime log introspection
Rule: The agent's own log searches never become searchable data for later searches.

#### Scenario: Ordinary records are marked as not introspection
- **GIVEN** a `shell` tool call completes
- **WHEN** its records are stored
- **THEN** they carry `introspection = 0`

### Requirement: Introspection records never contain search terms

The lifecycle records of `log_query` and `log_detail` MUST describe the arguments only as a fingerprint (`fp=<12 hex characters of the SHA-256 of the canonical JSON arguments>`), and TOOL_END MUST add `rows` (the number of records returned). No record MAY contain the query text, filter values or search terms of an introspection call. `log_query` MUST NOT emit an audit record of its parameters.

Feature: Runtime log introspection

#### Scenario: Search terms are not logged
- **GIVEN** the agent calls `log_query` with `text = "discovery"`
- **WHEN** the call completes
- **THEN** no record written during the call contains the string `discovery`
- **AND** its TOOL_START and TOOL_END records carry `introspection = 1` and an `fp=` argument fingerprint
- **AND** its TOOL_END record carries `rows` equal to the number of records returned

#### Scenario: A later search does not match earlier searches
- **GIVEN** the agent searched with `text = "catalog"` three times
- **WHEN** it searches with `text = "catalog"` again
- **THEN** none of the returned records originates from the earlier searches

### Requirement: Log tools expose the new record fields

`log_query` and `log_detail` MUST return the wide-column fields defined by the `sqlite-log-store` capability (for example `boot_id`, `call_id`, `step`, `tool`, `error_type`, `exit_code`) as top-level record fields whenever the column is not NULL, alongside the fields from `extra`, and the `tool` filter of `log_query` MUST match both rows that store the tool in the `tool` column and older rows that store it only inside `extra`.

Feature: Runtime log introspection

#### Scenario: New columns appear in returned records
- **GIVEN** a stored TOOL_FAILED record with `call_id = "a1b2c3d4e5f6"`, `step = 3` and `exit_code = 2`
- **WHEN** the agent reads it with `log_query` or `log_detail`
- **THEN** the returned record contains `call_id`, `step` and `exit_code` as top-level fields

#### Scenario: Tool filter spans old and new rows
- **GIVEN** an older row with `tool = "shell"` only inside `extra` and a new row with `tool = "shell"` in the `tool` column
- **WHEN** the agent calls `log_query` with `tool = "shell"` and no trace or prompt filter (full retention)
- **THEN** both rows match

### Requirement: Read-time masking uses the startup masking set

The read-time masking applied by `log_query`, `log_detail` and their dump artifacts MUST use the shared masking set built at startup (the `[secrets]` vault values, declared config credentials, MCP `env` and `headers` values, and secrets registered at run time) with no minimum length, and MUST NOT read the vault file.

Feature: Runtime log introspection

#### Scenario: A runtime-registered token is masked at read time
- **GIVEN** an OAuth access token was registered as a secret after startup
- **AND** a stored record contains that token
- **WHEN** the agent reads the record with `log_detail`
- **THEN** the returned record shows the masking placeholder in place of the token

#### Scenario: Short secrets are masked at read time
- **GIVEN** the vault contains `[secrets]` with `PIN = "1234"` and a stored record contains `pin=1234`
- **WHEN** the agent reads the record with `log_query`
- **THEN** the returned record contains `pin=` followed by the masking placeholder
- **AND** it does not contain `1234`

#### Scenario: Vault file is not read by log tools
- **GIVEN** the application has started
- **WHEN** the agent calls `log_query` and `log_detail`
- **THEN** the vault file is not opened
