# Vault Config Resolution Specification

## Purpose

Define how `sec:` prefixed values in config files are resolved against the agent vault at startup.

## Requirements

### Requirement: Config values prefixed with `sec:` resolve from vault

The configuration parser MUST recognize string values that are exactly `sec:KEY_NAME` and resolve them against the vault before validation. Resolution MUST use the startup vault snapshot and MUST look the key up by bare name across both `[secrets]` and `[values]`.

Feature: Vault config resolution
Rule: `sec:` prefix works anywhere `env:` works, including model fields, MCP env, and MCP headers. A key resolves from whichever vault section holds it; key names are unique across sections.

#### Scenario: Model API key uses `sec:` prefix
- **GIVEN** a model entry has `api_key = "sec:OPENAI_API_KEY"`
- **AND** the vault contains `"OPENAI_API_KEY": "sk-abc"`
- **WHEN** the application parses the configuration
- **THEN** the model's resolved `api_key` is `"sk-abc"`

#### Scenario: MCP server env uses `sec:` prefix
- **GIVEN** an MCP server entry has `[mcp_servers.env]` with `API_KEY = "sec:MCP_KEY"`
- **AND** the vault contains `"MCP_KEY": "token-xyz"`
- **WHEN** the application parses the configuration
- **THEN** the MCP server's resolved env contains `API_KEY = "token-xyz"`

#### Scenario: Telegram bot token uses `sec:` prefix
- **GIVEN** `[telegram]` has `bot_token = "sec:TELEGRAM_BOT_TOKEN"`
- **AND** the vault contains `"TELEGRAM_BOT_TOKEN": "99999:..."`
- **WHEN** the application parses the configuration
- **THEN** the resolved `bot_token` is `"99999:..."`

#### Scenario: Missing vault key fails startup
- **GIVEN** a config field uses `sec:MISSING_KEY`
- **AND** the vault does not contain `MISSING_KEY`
- **WHEN** the application parses the configuration
- **THEN** startup fails with a `ConfigError` identifying the missing key and the config field

#### Scenario: `sec:` and `env:` prefixes coexist
- **GIVEN** one config field uses `env:HOME_DIR`
- **AND** another config field uses `sec:API_KEY`
- **WHEN** the application parses the configuration
- **THEN** `env:HOME_DIR` resolves from the OS environment
- **AND** `sec:API_KEY` resolves from the vault
- **AND** both fields are available at runtime

#### Scenario: Provider field uses `sec:` prefix
- **GIVEN** `[providers.openai]` has `api_key = "sec:OPENAI_API_KEY"`
- **AND** the vault contains `"OPENAI_API_KEY": "sk-abc"`
- **AND** a model entry uses `provider = "openai"` without its own `api_key`
- **WHEN** the application parses the configuration
- **THEN** the provider's resolved `api_key` is `"sk-abc"`
- **AND** the model inherits `"sk-abc"` as its `api_key`

#### Scenario: OpenAI-compatible provider uses `sec:` prefix
- **GIVEN** a provider entry for xAI Grok uses `provider = "openai"`
- **AND** `[providers.grok]` has `api_key = "sec:XAI_API_KEY"`
- **AND** `[providers.grok]` has `base_url = "https://api.x.ai/v1"`
- **AND** the vault contains `"XAI_API_KEY": "sk-xai-..."`
- **WHEN** the application parses the configuration
- **THEN** the provider's resolved `api_key` is `"sk-xai-..."`
- **AND** models using `provider = "grok"` inherit both the key and base URL

#### Scenario: `sec:` resolves a key from the values section
- **GIVEN** `[providers.local]` has `base_url = "sec:LOCAL_URL"`
- **AND** the vault contains `[values]` with `LOCAL_URL = "http://10.0.0.5:8080/v1"`
- **WHEN** the application parses the configuration
- **THEN** the provider's resolved `base_url` is `"http://10.0.0.5:8080/v1"`

### Requirement: Later credential resolution uses the startup snapshot

Provider credential resolution performed after startup (for example during a `/models` refresh) MUST use the startup vault snapshot used for `sec:` resolution and MUST NOT re-read the vault file.

Feature: Vault config resolution

#### Scenario: Later credential resolution uses the startup snapshot
- **GIVEN** a provider credential uses `sec:OPENAI_API_KEY` and the application has started
- **AND** the operator has since changed `OPENAI_API_KEY` in the vault file
- **WHEN** a `/models` refresh resolves the provider credential
- **THEN** the credential resolved is the value loaded at startup
- **AND** the vault file is not opened
