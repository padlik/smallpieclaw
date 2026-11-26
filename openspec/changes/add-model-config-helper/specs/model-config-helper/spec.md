## ADDED Requirements

### Requirement: Single stdout-only invocation

The helper SHALL read only cwd config.toml as configuration, accept no arguments, and print deterministic TOML suggestions without activation or side effects. Success with review warnings SHALL return 0.

#### Scenario: Invocation boundary
- **GIVEN** a supported input file
- **WHEN** the helper is invoked
- **THEN** the following invocation and side-effect contract applies:

`python migrate_model_config.py` SHALL accept no arguments, read `config.toml` in the current working directory, and print deterministic suggested TOML with warning comments to stdout. It SHALL NOT write files, activate configuration, process scheduler files, read other configuration/state/secret files, resolve environment or vault references, make network requests, or prompt interactively. Successful suggestions SHALL return 0 with empty stderr, including when comments identify required manual review.

#### Scenario: Generate a suggestion without side effects
- **GIVEN** a supported legacy config and adjacent scheduler and secret files
- **WHEN** the helper is invoked without arguments
- **THEN** stdout is parseable suggested TOML and status is 0
- **AND** only config.toml is read as configuration, all files remain unchanged, and no network or credential resolution occurs

#### Scenario: Reject parameters
- **WHEN** the helper is invoked with any argument
- **THEN** status is 2, stdout is empty, and stderr contains fixed usage guidance

### Requirement: Supported shapes and safe failure

The helper SHALL recognize supported pre-catalog and current shapes, refuse malformed or mixed structures, and publish no partial output on errors. Current-shape input SHALL pass through semantically unchanged.

#### Scenario: Input classification and failure contract
- **GIVEN** legacy, current, unsupported or malformed input
- **WHEN** the helper classifies and processes it
- **THEN** the following shape and error rules apply:

The helper SHALL target the pre-catalog `a4dd00c` legacy shape: a nonempty models array with supported adapter/model fields and optional untyped provider-default tables. It SHALL refuse malformed containers, mixed legacy models/current typed providers, unsupported adapters, and `[llm]`-only input. Current input without models and with typed provider connections (including no providers) SHALL retain its semantic values without legacy reconstruction. Input/parse/shape/render errors SHALL return 1 with empty stdout and fixed-label stderr, never raw input, rejected values, exception messages or tracebacks.

#### Scenario: Malformed input does not leak values
- **GIVEN** config.toml has invalid TOML containing a credential-like sentinel
- **WHEN** the helper runs
- **THEN** status is 1, stdout is empty, and stderr explains the failure category without the sentinel or traceback

#### Scenario: Current configuration is not reinterpreted
- **GIVEN** a current configuration with typed connections and explicit auxiliary services
- **WHEN** the helper runs
- **THEN** parsing its output yields the original semantic values without inferred legacy service settings
- **AND** even leftover obsolete keys are unchanged: this path is pass-through, not validation or cleanup

#### Scenario: Unsupported historical or mixed shapes are refused
- **GIVEN** input is either llm-only or combines legacy models with typed providers
- **WHEN** the helper runs
- **THEN** status is 1 with safe stderr and empty stdout

### Requirement: Reconstruct distinct provider connections

The helper SHALL reconstruct effective legacy connections, preserve distinct accounts, and generate deterministic adapter-based IDs. It SHALL emit connection fields only, applying historical endpoints without redirecting credentials to new services.

#### Scenario: Effective connection reconstruction contract
- **GIVEN** supported legacy models and provider defaults
- **WHEN** connections are reconstructed
- **THEN** inheritance, grouping and endpoint behavior SHALL follow these rules:

For legacy models, the helper SHALL fill absent api_key/base_url from nonempty matching provider defaults, preserve explicit empty strings, and use model timeout then provider timeout then 120. It SHALL reconstruct Google/Anthropic hardcoded chat endpoints before grouping by adapter, credential source, final endpoint and timeout. Equal tuples SHALL share a connection; distinct tuples SHALL NOT merge. In first-model order, generated IDs SHALL be the adapter then adapter-2, adapter-3 and so on, preserving unused provider-default accounts afterward. Generated connections SHALL contain only type, api_key, base_url and request_timeout.

Google and Anthropic final chat endpoints SHALL be `https://generativelanguage.googleapis.com/v1beta` and `https://api.anthropic.com/v1`. OpenAI/OpenRouter missing endpoints SHALL NOT be invented. Ollama missing endpoints SHALL become the legacy `http://localhost:11434`, with a cloud-only incompatibility warning, never an automatic credential redirect.

#### Scenario: Model override creates a separate account
- **GIVEN** two openai models inherit the same endpoint and timeout but one overrides api_key with a different reference
- **WHEN** suggestions are generated
- **THEN** connections openai and openai-2 preserve the respective credential references
- **AND** no secret is resolved

#### Scenario: Ignored Google endpoints do not duplicate connections
- **GIVEN** two google models share key and timeout but contain different historically ignored endpoints
- **WHEN** suggestions are generated
- **THEN** one connection uses the historical Google endpoint with explanatory comments

#### Scenario: Missing Ollama endpoint is not redirected to cloud
- **GIVEN** an ollama model has no effective endpoint
- **WHEN** suggestions are generated
- **THEN** its connection uses http://localhost:11434 with a cloud-only incompatibility warning

#### Scenario: Missing OpenAI endpoint remains unresolved
- **GIVEN** an openai or openrouter model has no effective endpoint
- **WHEN** suggestions are generated
- **THEN** base_url is empty with a warning and no endpoint is invented

#### Scenario: Unused provider account is retained
- **GIVEN** a supported legacy provider-default account is not referenced by any model
- **WHEN** suggestions are generated
- **THEN** an additional connection preserves its effective adapter, credential, endpoint and timeout

### Requirement: Make embeddings explicit using old raw-runtime behavior

The helper SHALL emit explicit embedding provider, endpoint, credential source and model using legacy raw-runtime precedence. It SHALL distinguish absent from empty settings and SHALL NOT invent a model from unused typed defaults.

#### Scenario: Embedding reconstruction contract
- **GIVEN** a supported legacy file with or without an embeddings section
- **WHEN** embedding settings are reconstructed
- **THEN** active-model selection and embedding inheritance SHALL follow these rules:

The helper SHALL emit embeddings provider, base_url, api_key and model. It SHALL derive the legacy active model using an exact upstream-ID default_model match, or the first model when default_model is empty/absent; an unmatched/reference-dependent default SHALL warn without inventing an active model.

With no embeddings section, it SHALL use the effective raw active model fields and warn that the copied model needs embedding support. With a section present, provider SHALL default to openai but model SHALL NOT receive the unused typed default. Provider-table nonempty key/endpoint values SHALL fill absent keys only; explicit empty values SHALL bypass that layer and then fall back to the active model, as SHALL remaining missing values. Google embeddings SHALL use the historical Google endpoint. Non-native legacy embedding adapters SHALL become openai with a compatibility warning and their recovered raw embedding endpoint, not a chat-only hardcoded endpoint.

#### Scenario: Empty and absent credentials have different inheritance
- **GIVEN** embeddings uses openai, the openai provider table has one key reference, and the active model has another
- **WHEN** suggestions are generated with embeddings.api_key absent
- **THEN** embeddings uses the provider-table reference
- **AND** with embeddings.api_key explicitly empty it instead uses the active-model reference

#### Scenario: Missing section uses the old active model
- **GIVEN** no embeddings section and a valid exact default_model
- **WHEN** suggestions are generated
- **THEN** all four embedding fields are reconstructed from the effective active model, applying embedding adapter rules
- **AND** a comment advises checking embedding support without choosing another model

#### Scenario: Missing model is not fabricated
- **GIVEN** an embeddings section with a key and endpoint but no model
- **WHEN** suggestions are generated
- **THEN** model is an empty string with a field-path warning, not text-embedding-3-small

#### Scenario: Invalid main default does not invent embedding fallback
- **GIVEN** default_model matches no upstream ID and no embeddings section exists
- **WHEN** suggestions are generated
- **THEN** unrecoverable embedding fields are empty with warnings rather than copied from the first model
- **AND** graph independently follows its specified legacy fallback

#### Scenario: Non-native embedding adapter retains its compatible route
- **GIVEN** legacy embeddings uses anthropic with an explicit compatible endpoint, key and model
- **WHEN** suggestions are generated
- **THEN** embeddings.provider becomes openai with a compatibility warning
- **AND** its endpoint, credential reference and model are preserved rather than replaced by Anthropic chat settings

### Requirement: Make graph extraction explicit using old selector resolution

The helper SHALL emit all four explicit graph extraction fields using legacy selector resolution and historical endpoints, preserve graph options/enabled state, and SHALL NOT introduce runtime inheritance or a separate vector service.

#### Scenario: Graph reconstruction contract
- **GIVEN** a supported legacy file with optional graph settings
- **WHEN** extraction settings are reconstructed
- **THEN** selector resolution, output fields and enabled-state behavior SHALL follow these rules:

The helper SHALL emit graph extraction_provider, extraction_base_url, extraction_api_key and extraction_model. It SHALL resolve extraction_model or the old default using exact upstream ID, then case-insensitive name, then case-insensitive alias; ties SHALL use file order. An unresolved selector SHALL fall back to resolved old default then first model, with a warning when a supplied selector was not honored. Output SHALL contain the resolved model's adapter type, effective endpoint/key and exact upstream ID, using the corresponding historical chat endpoint rules.

It SHALL preserve other graph settings, including enabled. Absent/disabled graph sections SHALL receive recoverable explicit extraction settings without enabling graph. Neither runtime inheritance nor a separate graph embedding configuration SHALL be introduced.

#### Scenario: Graph alias identifies another provider
- **GIVEN** the main model is openai and extraction_model matches an anthropic model alias
- **WHEN** suggestions are generated
- **THEN** graph uses extraction_provider anthropic, the historical Anthropic endpoint, that model's key reference and exact upstream ID
- **AND** enabled and other graph settings remain unchanged

#### Scenario: Invalid graph selector follows the historical fallback
- **GIVEN** extraction_model does not resolve and the old default resolves
- **WHEN** suggestions are generated
- **THEN** graph extraction uses the old default model's recovered settings with an explanatory warning

### Requirement: Explain removals and unresolved values

The helper SHALL explain obsolete settings, changed retry/context semantics and genuinely unresolved fields through safe TOML comments. It SHALL preserve explicit current agent policies and SHALL NOT silently retain fallback or per-model generation behavior.

#### Scenario: Cleanup and warning contract
- **GIVEN** legacy obsolete settings or unresolved auxiliary fields
- **WHEN** the helper prepares suggestions
- **THEN** removals, policy precedence and comments SHALL follow these rules:

The helper SHALL remove models tables and obsolete agent default_model/background_model/fallback_model/fallback_models/ctx_max_tokens/diagnose_empty_responses plus llm_error_handling.retry_timeout_seconds, explaining removals through comments. It SHALL NOT promote per-model generation, capability, alias or context metadata into provider fields. It SHALL preserve an explicit compaction_threshold_tokens and otherwise leave it omitted with changed-semantics guidance rather than copy ctx_max_tokens.

It SHALL preserve explicit agent retry settings; otherwise it SHALL copy the active model's effective legacy max_retries/retry_delay (model, provider, then 5/2), warning that retries are now agent-wide. If no active target can be recovered, it SHALL leave those settings uninferred and warn. Different legacy model retry policies SHALL be reported as not all preservable.

Only genuinely unrecoverable auxiliary fields SHALL be empty with warnings, not information already derivable from the file and documented legacy constants. Warning comments SHALL identify static field/section paths without input values or credential/reference/endpoint/model text. Section warnings SHALL precede the affected section; document-wide warnings SHALL precede the document.

#### Scenario: Context limit is not silently renamed
- **GIVEN** agent.ctx_max_tokens exists and compaction_threshold_tokens does not
- **WHEN** suggestions are generated
- **THEN** neither ctx_max_tokens nor an inferred compaction_threshold_tokens appears as an active setting
- **AND** a comment explains the changed meaning and current default of 60000

#### Scenario: Removed values do not appear in warnings
- **GIVEN** obsolete settings contain sensitive sentinel text
- **WHEN** suggestions are generated
- **THEN** comments explain the removed field paths without the sentinel text
- **AND** no fallback or generation override is silently retained

#### Scenario: Retry policy becomes agent-wide
- **GIVEN** no explicit agent retry policy and the active model inherits retries from its provider
- **WHEN** suggestions are generated
- **THEN** agent retries use those effective values, or 5 and 2 when both model and provider omit them
- **AND** differing policies on other models produce a warning, while explicit agent values always take precedence

### Requirement: Preserve semantic values and document manual adoption

The helper SHALL preserve unrelated TOML semantic values and unresolved references, reparse output before publication, and document sensitive stdout and manual review/adoption without overwriting the input.

#### Scenario: Preservation and adoption contract
- **GIVEN** unrelated configuration and a user inspecting the README
- **WHEN** suggestions are generated and adoption guidance is read
- **THEN** preservation and documentation SHALL meet these rules:

Outside the documented transformations, the helper SHALL preserve TOML semantic values, including nested tables/arrays, Unicode and dates/times. It SHALL preserve unresolved credentials/references in configuration values without preserving original formatting/comments. It SHALL render and reparse the complete suggestion before stdout publication. README SHALL explain that output can contain secrets, may require edits, and can be redirected to a separate file such as config.new.toml; it SHALL warn against redirecting to the input config.toml. Selection SHALL remain through existing `/models` buttons.

#### Scenario: Unrelated settings survive serialization
- **GIVEN** config.toml includes nested MCP settings, arrays, Unicode, a TOML timestamp and secret references
- **WHEN** suggestions are generated and parsed
- **THEN** the unrelated values and references equal their input values
- **AND** successful stdout contains only TOML content and comments
