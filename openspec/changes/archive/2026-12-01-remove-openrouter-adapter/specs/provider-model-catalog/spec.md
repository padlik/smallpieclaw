## MODIFIED Requirements

### Requirement: Provider connections and canonical model identity

The application SHALL accept `[providers.<connection-id>]` entries containing only `type`, optional `api_key` source, `base_url`, and `request_timeout`, with adapters `openai`, `anthropic`, `google`, and cloud-only `ollama`, and no per-model entries, generation tuning, or retry settings. A selector SHALL be `<connection-id>/<upstream-id>`, split only at the first slash; both parts MUST be non-empty and used exactly as supplied; display names SHALL NOT be selectors.

#### Scenario: Upstream ID contains slashes
- **GIVEN** connection `router-main` is configured
- **WHEN** selector `router-main/vendor/model/revision` is resolved
- **THEN** the connection is `router-main`
- **AND** inference receives the exact upstream ID `vendor/model/revision`

#### Scenario: Unsupported per-model tuning is rejected
- **GIVEN** configuration contains a per-model tuning field or provider retry override
- **WHEN** the configuration is validated
- **THEN** validation reports the unsupported field and its replacement path
- **AND** the field is not silently ignored or promoted to hidden runtime tuning

#### Scenario: Malformed selector shape is rejected locally
- **GIVEN** a selector is `gpt-x`, `/gpt-x`, `openai-prod/`, or an empty string
- **WHEN** it is resolved
- **THEN** resolution fails locally with an actionable selector-shape error
- **AND** no provider request is sent

#### Scenario: Selector is not normalized
- **GIVEN** connection `openai-prod` is configured
- **WHEN** selector ` openai-prod/gpt-x` or `OpenAI-Prod/gpt-x` is resolved
- **THEN** the connection part is used exactly and is reported as an unknown connection
- **AND** no trimmed, case-folded, or aliased connection is substituted

#### Scenario: Padded upstream ID is transmitted unchanged
- **GIVEN** connection `openai-prod` is configured
- **WHEN** selector `openai-prod/ gpt-x ` is admitted
- **THEN** the non-empty upstream part ` gpt-x ` is pinned and sent unchanged to the provider
- **AND** any provider rejection is reported normally without trimming or substituting another model

#### Scenario: Retired openrouter adapter is rejected
- **GIVEN** a connection is configured with `type = "openrouter"`
- **WHEN** the configuration is validated at startup
- **THEN** startup fails with the generic unsupported-adapter error listing `openai`, `anthropic`, `google`, and `ollama`
- **AND** no alias, migration hint, or fallback to `openai` is applied

#### Scenario: OpenAI-compatible service is handled like OpenAI
- **GIVEN** a connection is configured with `type = "openai"` and an explicit `base_url` of an OpenAI-compatible service such as OpenRouter
- **WHEN** it is used for chat or model discovery
- **THEN** it behaves identically to any other `openai` connection with no adapter-specific paging or metadata
- **AND** discovered context, output, and vision metadata for its models are unknown
