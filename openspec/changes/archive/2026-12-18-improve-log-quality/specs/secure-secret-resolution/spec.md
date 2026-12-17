## REMOVED Requirements

### Requirement: File-backed vault storage
**Reason**: Its scenario "Vault file is overridden by environment variable" describes the `SPC_VAULT_FILE` override, which was retired by the xdg-directories change (ADR-0019 decision 4; `agent-scoped-directories` "Vault is always at the XDG state path"). No code reads that variable, so the scenario contradicts the implemented behaviour and the canonical directory spec.

**Migration**: Replaced by "File-backed vault at the XDG state path", which keeps the `[vault]` section, the load-at-startup rule and the existing, missing-file and invalid-TOML scenarios unchanged, and states that no environment variable or config field overrides the path. Operators who set `SPC_VAULT_FILE` must move that vault to `~/.local/state/<agent_name>/secrets.toml`; the variable has had no effect since the xdg-directories change.

### Requirement: Vault supports arbitrary string values
**Reason**: The vault is now validated and split into `[secrets]` (credentials, masked) and `[values]` (plain settings, not masked). Values remain strings and either section can hold keys, tokens, URLs or headers, but the application now inspects the layout and value types.

**Migration**: Move every key under `[secrets]` (credentials) or `[values]` (plain settings such as URLs, hosts, ports, user names). A legacy flat vault keeps working: all its keys are treated as `[secrets]` and a startup warning asks for migration. See the "Vault separates secrets from plain values" requirement.

## ADDED Requirements

### Requirement: Vault separates secrets from plain values

The vault file MUST consist of at most two tables, `[secrets]` and `[values]`, each holding only string values.

Feature: Vault secret manager
Rule: `[secrets]` holds credentials (masked in logs and shell output; `secret_get` asks for confirmation). `[values]` holds plain settings (never masked; `secret_get` returns them without confirmation). Both remain plain strings usable by `sec:` references.

#### Scenario: Sectioned vault is accepted
- **GIVEN** the vault contains `[secrets]` with `OPENAI_API_KEY = "sk-abc123"` and `[values]` with `OLLAMA_HOST = "http://localhost:11434"`
- **WHEN** the application starts
- **THEN** both keys are available by exact name
- **AND** `OPENAI_API_KEY` is classified as a secret and `OLLAMA_HOST` as a plain value

#### Scenario: Values section holds a base URL
- **GIVEN** the vault contains `[values]` with `OLLAMA_HOST = "http://localhost:11434"`
- **WHEN** a config field uses `sec:OLLAMA_HOST`
- **THEN** the resolved value is `"http://localhost:11434"`

#### Scenario: Secrets section holds a bearer header
- **GIVEN** the vault contains `[secrets]` with `AUTH_HEADER = "Bearer sk-xyz"`
- **WHEN** a config field uses `sec:AUTH_HEADER`
- **THEN** the resolved value is `"Bearer sk-xyz"`

#### Scenario: Short secret values are reported
- **GIVEN** the vault contains `[secrets]` with `PIN = "1234"`
- **WHEN** the application starts
- **THEN** one WARNING is logged naming `PIN` as a `[secrets]` key shorter than 6 characters that is not masked in logs
- **AND** the warning does not contain the value `1234`

### Requirement: Legacy flat vault is accepted as secrets

A vault made only of top-level string keys (the legacy flat format) MUST be accepted and treated as if all keys were in `[secrets]`, with one WARNING per startup asking the operator to migrate.

Feature: Vault secret manager

#### Scenario: Legacy flat vault is treated as secrets
- **GIVEN** the vault contains only top-level string keys `A = "value-one"` and `B = "value-two"`
- **WHEN** the application starts
- **THEN** startup succeeds and both keys are classified as secrets
- **AND** exactly one WARNING is logged: `Vault uses the legacy flat format; all keys are treated as [secrets]. Move them under [secrets] or [values].`

### Requirement: Invalid vault layouts stop startup

Key names MUST be unique across both tables. Any layout other than `[secrets]`/`[values]` tables of string values or the legacy flat format MUST stop startup with a `ConfigError` that names the offending table or key and how to fix it.

Feature: Vault secret manager

#### Scenario: Unsupported table stops startup
- **GIVEN** the vault contains a table `[jira]`
- **WHEN** the application starts
- **THEN** startup fails with a `ConfigError` stating `Vault table [jira] is not supported: move its keys under [secrets] or [values].`

#### Scenario: Top-level keys mixed with sections stop startup
- **GIVEN** the vault contains a top-level key `X = "v"` and a `[secrets]` table
- **WHEN** the application starts
- **THEN** startup fails with a `ConfigError` naming key `X` and asking to move it into a section

#### Scenario: Duplicate key across sections stops startup
- **GIVEN** the vault contains `TOKEN` in both `[secrets]` and `[values]`
- **WHEN** the application starts
- **THEN** startup fails with a `ConfigError` stating that key `TOKEN` appears in both sections and key names must be unique

#### Scenario: Non-string value stops startup
- **GIVEN** the vault contains `[values]` with `PORT = 443` (an integer)
- **WHEN** the application starts
- **THEN** startup fails with a `ConfigError` stating that key `PORT` must be a string

### Requirement: Vault is read once into an immutable snapshot

The vault file MUST be read, parsed and validated exactly once per process, at startup, into an immutable in-memory snapshot; every consumer (`sec:` config resolution, provider credential resolution, embedding and graph-memory credentials, `secret_get`, masking) MUST read from that snapshot and MUST NOT open the vault file again.

Feature: Vault secret manager
Rule: The file is read once at startup; changes to it take effect only after a restart.

#### Scenario: Vault is read once per process
- **GIVEN** the application has started with a vault file
- **WHEN** configuration is resolved, provider credentials are resolved on a later `/models` refresh, and `secret_get` is called
- **THEN** the vault file was opened exactly once, during startup
- **AND** every consumer received values from the in-memory snapshot

#### Scenario: Vault edits need a restart
- **GIVEN** the application is running
- **WHEN** the operator adds or changes a key in the vault file
- **THEN** `secret_get` and credential resolution keep returning the values loaded at startup
- **AND** the new values take effect after the application is restarted

### Requirement: File-backed vault at the XDG state path

The application MUST support a `[vault]` config section with a `type` field, and SHALL load key-value pairs from a TOML file at startup when `type = "file"`. The vault path is always `~/.local/state/<agent_name>/secrets.toml` (XDG_STATE_HOME), consolidated alongside other agent state files; no environment variable or config field overrides it.

Feature: Vault secret manager
Rule: Agent-scoped secrets live in a single TOML file under XDG_STATE_HOME, referenced by key name.

#### Scenario: Vault file exists and contains secrets
- **GIVEN** the `[vault]` section has `type = "file"`
- **AND** a TOML file exists at `~/.local/state/<agent_name>/secrets.toml`
- **WHEN** the application starts
- **THEN** the vault is loaded into memory
- **AND** keys are accessible by exact name

#### Scenario: Vault file is missing
- **GIVEN** the config contains at least one `sec:` reference
- **AND** the vault file does not exist
- **WHEN** the application parses the configuration
- **THEN** startup fails with a clear error indicating the vault file is missing

#### Scenario: Vault file contains invalid TOML
- **GIVEN** the vault file exists but is not valid TOML
- **WHEN** the application attempts to load the vault
- **THEN** startup fails with a clear error indicating the vault file is corrupt

#### Scenario: Retired vault path environment variable is ignored
- **GIVEN** a TOML file exists at `~/.local/state/<agent_name>/secrets.toml`
- **AND** the environment variable `SPC_VAULT_FILE` is set to the path of another vault file
- **WHEN** the application starts
- **THEN** the vault is loaded from `~/.local/state/<agent_name>/secrets.toml`
- **AND** the file named by `SPC_VAULT_FILE` is never opened
