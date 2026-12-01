## MODIFIED Requirements

### Requirement: Required output cap is sent only where the adapter requires it

`agent.required_output_cap_tokens` SHALL be a positive integer with default `1024`, sent as the output-token parameter only for adapters whose API requires one, currently `anthropic`. Requests for other adapters SHALL omit optional output caps, `temperature`, and `top_p`. The value SHALL NOT be sized from context, discovered limits, or the input estimate; graph extraction's fixed cap is separate.

#### Scenario: Anthropic request carries the configured cap
- **GIVEN** a run is pinned to an `anthropic` connection and the setting is unset
- **WHEN** an ordinary request is sent
- **THEN** the wire payload carries `max_tokens = 1024` regardless of input size or discovered limits

#### Scenario: Optional adapters omit generation fields
- **GIVEN** a run is pinned to an `openai`, `google`, or `ollama` connection
- **WHEN** an ordinary chat, native-tool, or JSON request is sent
- **THEN** the payload contains no output cap, `temperature`, or `top_p`

#### Scenario: Invalid cap setting is rejected
- **GIVEN** `agent.required_output_cap_tokens` is `0`, negative, a boolean, or a string
- **WHEN** configuration is validated
- **THEN** startup fails with an actionable error naming the key
