## MODIFIED Requirements

### Requirement: Legacy model tables are rejected without conversion

Configuration validation SHALL reject a top-level `[[models]]` table and any of its fields (`name`, `provider`, `model`, `api_key`, `base_url`, `request_timeout`, `max_tokens`, `temperature`, `top_p`, `vision`, `reasoning`, `aliases`, `context_window`, `max_retries`, `retry_delay`) with an actionable error naming `[providers.<connection-id>]` and `/models`. The daemon SHALL NOT convert legacy configuration, and no startup error SHALL refer to a helper. The sole standalone exception SHALL be explicitly invoking `python migrate_model_config.py` without arguments to read `./config.toml` and print suggested TOML with warning comments as specified by model-config-helper; it SHALL NOT write or activate configuration or change scheduler, cache or model-selection state.

#### Scenario: Legacy models table is rejected
- **GIVEN** `config.toml` contains a `[[models]]` entry with any of the listed fields
- **WHEN** configuration is validated
- **THEN** startup fails with an error naming `[[models]]` and directing the operator to `[providers.<connection-id>]` and `/models`
- **AND** the error does not mention a helper and no value is converted

#### Scenario: Optional helper does not provide runtime compatibility
- **GIVEN** the helper was explicitly invoked and printed a suggestion
- **WHEN** the unchanged legacy file is passed to daemon validation
- **THEN** it is still rejected
- **AND** the helper has changed no input, selection, cache or scheduler files
