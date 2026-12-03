# model-effort Specification

## Purpose

Define how operators select and save reasoning effort per provider connection and exact model, how admission fixes the effective setting for each run, and how supported adapters encode it without affecting auxiliary inference.

## Requirements

### Requirement: Default and selectable effort are distinct

Initial or unmatched effort SHALL be `default` (omission). Choices SHALL require exact matched advertised controls and actual adapter encoding: Ollama named `think` strings or toggle booleans; OpenAI-compatible named `reasoning_effort` strings. Anthropic/Google SHALL stay default-only. Budget/unknown kinds SHALL remain advisory; catalog default SHALL mean omission, null SHALL NOT be selectable, and none SHALL require explicit advertisement.

#### Scenario: New model uses provider default
- **GIVEN** a model has no deliberate effort preference
- **WHEN** a conversational request is sent
- **THEN** no `think` or `reasoning_effort` override is added
- **AND** no capability probe or extra inference request is made

#### Scenario: Ollama advertises a toggle and named levels
- **GIVEN** an official-cloud model advertises a toggle and levels `low`, `high`, `max`
- **WHEN** `/effort` presents choices
- **THEN** default, toggle:on, toggle:off, low, high and max are available
- **AND** selecting toggle:off sends boolean false while selecting max sends the exact string `max`

#### Scenario: OpenAI-compatible provider advertises named effort
- **GIVEN** an `openai` connection's exact matched model advertises `none`, `low`, `high`
- **WHEN** a request with deliberately selected `high` is sent
- **THEN** it contains `reasoning_effort` equal to `high`
- **AND** model identity, destination and owning credential remain unchanged

#### Scenario: Unsupported adapter or control remains default-only
- **GIVEN** a Google or Anthropic model advertises effort, or an Ollama/OpenAI model advertises only a token budget
- **WHEN** `/effort` presents encodable settings
- **THEN** only default is offered
- **AND** no effort field or inferred budget is added to requests

### Requirement: Public reasoning controls have a narrow dynamic schema

The decoder SHALL normalize additive `reasoning_options` array entries of type `toggle`, `effort` with `values`, and `budget_tokens` with optional finite bounds. Known objects SHALL accept only documented keys; malformed or unknown options SHALL NOT discard valid siblings. Named values SHALL remain dynamic and exact; null, `"null"`, `"default"`, non-string, empty and whitespace-only entries SHALL NOT become selectable.

#### Scenario: Mixed control objects retain their typed meanings
- **GIVEN** options contain `{"type":"toggle"}`, `{"type":"effort","values":["off","max",null,"null","default"]}` and `{"type":"budget_tokens"}`
- **WHEN** the model's public metadata is normalized
- **THEN** toggle and named off/max controls remain distinct and the unbounded budget remains advisory
- **AND** no null/default value becomes a named choice

#### Scenario: Malformed sibling options do not erase valid controls
- **GIVEN** valid effort values beside an unknown type, an extra-key toggle or an invalid budget
- **WHEN** the decoder normalizes the model
- **THEN** valid named values and unrelated model metadata remain usable
- **AND** invalid options supply no control

#### Scenario: Optional budget bounds use the public numeric contract
- **GIVEN** budget min and max may each be absent
- **WHEN** bounds are present
- **THEN** min must be a finite JSON number at least -1 and max must be a finite JSON number at least 0, excluding booleans
- **AND** min must not exceed max when both exist; invalid bounds discard that option without creating a selectable setting

#### Scenario: Missing controls differ from known empty controls
- **GIVEN** one model omits reasoning_options and another supplies an empty array
- **WHEN** metadata is normalized
- **THEN** the former controls are unknown and the latter advertise no caller controls
- **AND** neither case infers a reasoning boolean or invents a selectable option

### Requirement: Deliberate effort is remembered independently per connection and model

Effort SHALL be stored separately from unchanged model selection, per configured connection and exact upstream ID, and restored across restart/switching without account sharing. Authorized changes SHALL save atomically before publication/success; default SHALL clear the override. Automatic paths SHALL NOT create, repair or rewrite preferences. Corrupt effort state SHALL warn and default without disabling model selection; deliberate effort selection SHALL permit recovery.

#### Scenario: Switching models restores prior choices
- **GIVEN** `cloud/model-a` saves high and `cloud/model-b` has no preference
- **WHEN** the operator switches to model-b and then returns to model-a
- **THEN** model-b uses default and model-a restores high
- **AND** the same choices survive a restart

#### Scenario: Separate connections do not share effort intent
- **GIVEN** two connections map to the same catalog model
- **WHEN** high is saved for one connection
- **THEN** the other connection remains at its own saved choice or default

#### Scenario: Save failure does not report success
- **GIVEN** a prior saved choice and active effective setting
- **WHEN** a deliberate effort save fails
- **THEN** prior bytes and in-memory intent remain unchanged
- **AND** the operator receives a safe failure

#### Scenario: Default clears a saved override
- **GIVEN** a model has saved high
- **WHEN** the operator deliberately selects default
- **THEN** the pair's override is cleared durably before success is reported
- **AND** future admissions send no effort override

#### Scenario: Catalog change does not rewrite operator intent
- **GIVEN** high is saved for a model
- **WHEN** a successful refresh removes high or the model's enrichment becomes unmatched
- **THEN** future admissions use effective default and the saved high preference remains unchanged
- **AND** `/effort` distinguishes saved high from effective default

#### Scenario: Corrupt effort state does not repair model selection
- **GIVEN** effort state is corrupt and model selection is independently valid or corrupt
- **WHEN** startup loads preferences
- **THEN** effective effort is default and corrupt files remain untouched
- **AND** existing model-selection recovery rules remain unchanged

#### Scenario: Deliberate effort selection recovers corrupt effort state only
- **GIVEN** unreadable or corrupt effort state and an active model
- **WHEN** an authorized operator deliberately selects a valid effort
- **THEN** the effort file can be replaced atomically before success
- **AND** model-selection state remains unchanged

### Requirement: Every conversational execution pins its effective effort

Admission SHALL capture target and effective effort/metadata together before credential resolution into an immutable pin. Main, on-demand, plan, diagnostic and scheduled runs, including explicit targets, SHALL use their pair's setting. Automatic summaries SHALL reuse the pin; manual compression/resume SHALL admit current settings once, preserving ownership, attempts and checkpoint safety. Embeddings/graph extraction SHALL NOT read conversational effort.

#### Scenario: Changing effort does not change a running execution
- **GIVEN** a run was admitted with low
- **WHEN** the operator saves high or refresh changes the advertised controls
- **THEN** its later tool turns, retries and automatic summaries retain low
- **AND** later admissions use the newly effective choice

#### Scenario: Explicit scheduled target uses its own preference
- **GIVEN** Main uses model-a at low and a scheduled target names model-b with saved high
- **WHEN** the scheduled execution is admitted
- **THEN** model-b is pinned with high independently of Main
- **AND** no new admission occurs during that execution's later requests

#### Scenario: Resume and manual compression use current settings
- **GIVEN** current active model effort is high and an older checkpoint used low
- **WHEN** the operator resumes that checkpoint or invokes idle manual compression
- **THEN** the owned execution admits current high once
- **AND** existing client cleanup, checkpoint retirement and no-tool-replay behavior remain intact

#### Scenario: Auxiliary inference remains independent
- **GIVEN** the same upstream name appears in chat and graph or embedding configuration
- **WHEN** conversational effort is changed
- **THEN** graph and embedding requests remain unchanged

### Requirement: Effort encoding preserves the transport contract

Only actual OpenAI/Ollama adapters SHALL encode effort across text/JSON/native modes. Ollama SHALL preserve advertised strings via its existing serialized hook, without SDK upgrade, after origin/auth/model/stream checks and before body/length rebuilding and send counting. Default SHALL omit effort; conflicting SDK values SHALL fail before send. Rejection SHALL use existing safe handling without effort substitution/removal, probes or model fallback.

#### Scenario: Ollama level outside SDK literals reaches the wire
- **GIVEN** models.dev advertises max and the installed SDK validates only low, medium and high
- **WHEN** an admitted max request is serialized
- **THEN** the validated request contains `think` equal to `max` before the single counted send
- **AND** tool schemas and existing transport safety checks are preserved

#### Scenario: Default and unrelated adapters retain their wire behavior
- **GIVEN** effort is default or the actual adapter is Google or Anthropic
- **WHEN** existing request modes build their payloads
- **THEN** effort fields are absent even when Google reuses an OpenAI payload helper
- **AND** existing output-cap, temperature and compaction policies are unchanged

#### Scenario: Provider rejects an advertised setting
- **GIVEN** an admitted high request is rejected by the provider
- **WHEN** failure is handled
- **THEN** existing safe failure reporting and attempt accounting apply
- **AND** no request with a substituted effort, omitted effort or different model is made as a remedy
