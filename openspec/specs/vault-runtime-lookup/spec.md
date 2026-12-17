# Vault Runtime Lookup Specification

## Purpose

Define the `secret_get` built-in tool that allows the agent (LLM) to retrieve vault values at runtime with user confirmation.

## Requirements

### Requirement: Built-in tool `secret_get` retrieves vault values

The application MUST provide a `secret_get` built-in tool that reads a value from the startup vault snapshot by key and returns it to the agent. Every other key — a `[secrets]` key or a key the vault does not contain — MUST require user confirmation before its value or its absence is revealed.

Feature: Vault runtime lookup

#### Scenario: Agent requests a vault value
- **GIVEN** the vault contains `[secrets]` with `API_TOKEN = "tok-abcdef"`
- **AND** the agent calls `secret_get` with `key = "API_TOKEN"`
- **WHEN** the user approves the confirmation
- **THEN** the tool returns `"tok-abcdef"` in the `output` field
- **AND** the tool result has `success = true`

#### Scenario: User denies vault value retrieval
- **GIVEN** the agent calls `secret_get` with `key = "SECRET_KEY"` that is not in `[values]`
- **WHEN** the user denies the confirmation
- **THEN** the tool does NOT reveal the value or whether the key exists
- **AND** the tool returns an error indicating the request was denied
- **AND** the agent must handle the error (e.g. abort the task)

#### Scenario: Missing key in vault after user approval
- **GIVEN** the agent calls `secret_get` with `key = "MISSING_KEY"`
- **AND** the user approves the confirmation
- **AND** the vault does not contain `MISSING_KEY`
- **WHEN** the tool looks the key up after approval
- **THEN** it returns an error indicating the key was not found in the vault
- **AND** the agent must report the error to the user

#### Scenario: Vault is NOT consulted before confirmation
- **GIVEN** the agent calls `secret_get` with a key that is not in `[values]`
- **WHEN** the tool is dispatched
- **THEN** the built-in executor returns `requires_confirmation = True` whether or not the key exists in `[secrets]`
- **AND** the Telegram approval dialog shows the key name without the value and without indicating whether the key exists

#### Scenario: Lookup uses the startup snapshot
- **GIVEN** the application has started and the operator then changes `API_TOKEN` in the vault file
- **WHEN** the agent retrieves `API_TOKEN` with approval
- **THEN** the tool returns the value loaded at startup
- **AND** the vault file is not opened

### Requirement: Plain values are returned without confirmation

For `secret_get`, a key held in `[values]` MUST be returned without user confirmation.

Feature: Vault runtime lookup
Rule: Plain settings in `[values]` are returned directly. For any key not in `[values]`, `secret_get` requires user confirmation BEFORE revealing whether the key exists or what it holds; only `[values]` membership is checked before confirmation, so the agent cannot probe which secret names exist.

#### Scenario: Agent requests a plain value
- **GIVEN** the vault contains `[values]` with `OLLAMA_HOST = "http://localhost:11434"`
- **AND** the agent calls `secret_get` with `key = "OLLAMA_HOST"`
- **WHEN** the tool is dispatched
- **THEN** no confirmation is requested
- **AND** the tool returns `"http://localhost:11434"` in the `output` field with `success = true`

### Requirement: Retrieved vault values are never logged

The value returned by `secret_get` MUST NOT appear in any log record; lifecycle records carry the key only.

Feature: Vault runtime lookup

#### Scenario: Retrieved values are not logged
- **GIVEN** the agent retrieves `OLLAMA_HOST` from `[values]` and `API_TOKEN` from `[secrets]`
- **WHEN** the tool lifecycle records are written
- **THEN** each record carries the key name only
- **AND** no log record contains either value
