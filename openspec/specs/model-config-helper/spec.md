# model-config-helper Specification

## Purpose

Define the optional, offline `migrate_model_config.py` helper that reads a pre-catalog `./config.toml` and prints a source-preserving suggestion for the current provider, embeddings and graph-extraction configuration, without writing, activating or validating configuration at runtime.

## Requirements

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

The helper SHALL recognize supported pre-catalog and current shapes, refuse malformed or mixed structures, and publish no partial output on errors. Current-shape input SHALL pass through exactly unchanged, including formatting and comments.

#### Scenario: Input classification and failure contract
- **GIVEN** legacy, current, unsupported or malformed input
- **WHEN** the helper classifies and processes it
- **THEN** the following shape and error rules apply:

The helper SHALL target the pre-catalog `a4dd00c` legacy shape: a nonempty models array with supported adapter/model fields and optional untyped provider-default tables. It SHALL refuse malformed containers, mixed legacy models/current typed providers, unsupported adapters, and `[llm]`-only input. Current input without models and with typed provider connections (including no providers) SHALL be returned as the original text without reconstruction, cleanup, generated warnings or reformatting. Input/parse/shape/source-mapping/render errors SHALL return 1 with empty stdout and fixed-label stderr, never raw input, rejected values, exception messages or tracebacks.

#### Scenario: Malformed input does not leak values
- **GIVEN** config.toml has invalid TOML containing a credential-like sentinel
- **WHEN** the helper runs
- **THEN** status is 1, stdout is empty, and stderr explains the failure category without the sentinel or traceback

#### Scenario: Current configuration is not reinterpreted
- **GIVEN** a current configuration with typed connections and explicit auxiliary services
- **WHEN** the helper runs
- **THEN** its output equals the original text, including comments, whitespace, line endings and final-newline state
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

The helper SHALL remove models tables and obsolete agent default_model/background_model/fallback_model/fallback_models/ctx_max_tokens/diagnose_empty_responses plus llm_error_handling.retry_timeout_seconds from the active configuration by retaining their original statements as comments in place inside explanatory header/footer blocks. It SHALL NOT promote per-model generation, capability, alias or context metadata into provider fields. It SHALL preserve an explicit compaction_threshold_tokens and otherwise leave it omitted with changed-semantics guidance rather than copy ctx_max_tokens.

It SHALL preserve explicit agent retry settings; otherwise it SHALL copy the active model's effective legacy max_retries/retry_delay (model, provider, then 5/2), warning that retries are now agent-wide. If no active target can be recovered, it SHALL leave those settings uninferred and warn. Different legacy model retry policies SHALL be reported as not all preservable.

Only genuinely unrecoverable auxiliary fields SHALL be empty with warnings, not information already derivable from the file and documented legacy constants. Newly generated explanatory comments and errors SHALL identify static field/section paths without input values or credential/reference/endpoint/model text. Original text retained in deprecated blocks is exempt from that generated-text rule and SHALL NOT be redacted or deleted. Explanations SHALL be adjacent to the affected original block or field; document-wide warnings SHALL precede the document.

#### Scenario: Context limit is not silently renamed
- **GIVEN** agent.ctx_max_tokens exists and compaction_threshold_tokens does not
- **WHEN** suggestions are generated
- **THEN** neither ctx_max_tokens nor an inferred compaction_threshold_tokens appears as an active setting
- **AND** a comment explains the changed meaning and current default of 60000

#### Scenario: Removed values do not appear in warnings
- **GIVEN** obsolete settings contain sensitive sentinel text
- **WHEN** suggestions are generated
- **THEN** newly generated explanations identify only static field paths and do not repeat the sentinel text
- **AND** the sentinel remains only in retained original source text or an explicitly reconstructed configuration value
- **AND** no deprecated fallback or generation override remains active

#### Scenario: Retry policy becomes agent-wide
- **GIVEN** no explicit agent retry policy and the active model inherits retries from its provider
- **WHEN** suggestions are generated
- **THEN** agent retries use those effective values, or 5 and 2 when both model and provider omit them
- **AND** differing policies on other models produce a warning, while explicit agent values always take precedence

### Requirement: Preserve source text and document manual adoption

The helper SHALL preserve original source lines and unrelated text, retain deprecated statements as comments in place, place replacements locally, and verify active semantic values before publication. Documentation SHALL explain sensitive retained text and manual adoption without overwriting the input.

#### Scenario: Preservation and adoption contract
- **GIVEN** unrelated configuration and a user inspecting the README
- **WHEN** suggestions are generated and adoption guidance is read
- **THEN** preservation and documentation SHALL meet these rules:

The helper SHALL keep every original line's content in its original order, including comments, blank lines, indentation, quoting and inline comments. Outside the documented deprecation prefixes and inserted content, source text SHALL be copied verbatim. It SHALL preserve unresolved credentials/references, including original values retained in deprecated comments. README SHALL explain that active values and retained comments can contain secrets, suggestions may require edits, and output can be redirected to a separate file such as config.new.toml; it SHALL forbid redirecting onto input config.toml. Selection SHALL remain through existing `/models` buttons.

#### Scenario: Unrelated settings survive without reformatting
- **GIVEN** config.toml includes nested MCP settings, arrays, Unicode, a TOML timestamp and secret references
- **WHEN** suggestions are generated and parsed
- **THEN** all unrelated source lines appear verbatim in their original order
- **AND** parsing the output preserves their semantic values and unresolved references
- **AND** successful stdout contains only TOML content and comments

#### Scenario: MCP layout remains unchanged
- **GIVEN** config.toml contains `[[mcp_servers]]` entries with nested env and oauth tables, commented examples and blank lines
- **WHEN** the helper migrates model settings
- **THEN** those MCP lines remain exactly as written at their original relative location
- **AND** they are not flattened into an inline array or moved before other original sections

#### Scenario: Line endings and final newline survive
- **GIVEN** supported input uses LF or CRLF line endings, with or without a final newline
- **WHEN** the helper generates a suggestion
- **THEN** original line terminators remain unchanged on copied lines
- **AND** inserted lines use the first source line-ending style, or LF when none exists
- **AND** output retains the input's final-newline state

#### Scenario: Appending after an unterminated source line
- **GIVEN** a supported legacy file has no final newline and requires a wholly absent graph section
- **WHEN** the helper appends that section
- **THEN** it adds only the separator needed after the original final line
- **AND** preserves that line's content and leaves the new final output line unterminated

### Requirement: Retain deprecated source in marked blocks

The helper SHALL preserve deprecated or superseded statements at their original location inside explanatory BEGIN/END comment blocks. It SHALL disable complete TOML statements, not just their first lines, and SHALL leave unrelated source unchanged.

#### Scenario: Original deprecated field remains reviewable
- **GIVEN** agent.default_model has indentation and an inline comment
- **WHEN** the helper disables that setting
- **THEN** the original statement appears in place with only a `# ` prefix added
- **AND** fixed explanatory BEGIN/END markers surround it
- **AND** no active agent.default_model remains

#### Scenario: Complete models blocks remain in place
- **GIVEN** a file has several models blocks with tuning values, aliases and original comments
- **WHEN** suggestions are generated
- **THEN** every model block is retained as commented source where it originally appeared
- **AND** its original comments and blank lines remain unchanged
- **AND** no models entries remain in the parsed active configuration

#### Scenario: Multiline values are fully disabled
- **GIVEN** a deprecated statement contains a multiline array or string with header-like text, blank lines and comment-like lines
- **WHEN** the helper disables it
- **THEN** every nonblank active source line is commented and the entire original statement remains in order
- **AND** original standalone comments and blank lines are unchanged
- **AND** header-like text inside the value never creates a source section

#### Scenario: Original marker-like comments are inert
- **GIVEN** original comments resemble the helper's BEGIN/END markers
- **WHEN** the helper builds a suggestion
- **THEN** those comments are preserved and never used as trusted edit boundaries
- **AND** generated markers contain static labels rather than user-supplied provider names or values

### Requirement: Place replacement settings beside their sources

The helper SHALL group generated connections at the original provider section, keep replaced fields beside their original statements and place missing fields in the correct logical section. Placement SHALL NOT change connection identity, grouping or reconstruction semantics.

#### Scenario: Connections replace the original provider section
- **GIVEN** a legacy openai provider section occurs before several model blocks
- **WHEN** distinct effective openai connections are reconstructed
- **THEN** the original provider section is retained inside a commented deprecation block
- **AND** all generated openai connections follow it immediately at that location
- **AND** their IDs follow the existing first-model assignment and tuple-deduplication rules regardless of their physical position

#### Scenario: Models do not become provider insertion sites
- **GIVEN** each model adapter has an original provider section
- **WHEN** the helper disables model blocks
- **THEN** provider connections appear at their original provider sections, not beside the model blocks

#### Scenario: Missing provider section uses a deterministic fallback
- **GIVEN** a model adapter has no original provider section
- **WHEN** the helper generates connections for it
- **THEN** its connections are inserted before the first deprecated model block
- **AND** several such adapters follow deterministic first-model order

#### Scenario: Changed field is replaced locally
- **GIVEN** an existing graph extraction field must change after resolving the legacy selector
- **WHEN** the helper prepares the graph section
- **THEN** the old statement remains commented inside markers at its original location
- **AND** the active replacement follows that block immediately
- **AND** unchanged fields, comments and formatting remain verbatim

#### Scenario: Missing field stays within its logical section
- **GIVEN** an embeddings section lacks api_key and is followed by a nested or unrelated table
- **WHEN** the key source is reconstructed
- **THEN** the new field is added within the embeddings logical section before leaving its owned statements
- **AND** it is never attached to the nested or unrelated table

#### Scenario: Inline section is preserved before replacement
- **GIVEN** embeddings is written as an inline table and requires a missing field
- **WHEN** the helper reconstructs its explicit settings
- **THEN** the complete original assignment remains commented inside markers
- **AND** one completed replacement assignment follows immediately in the same valid TOML context
- **AND** unrelated values inside the table are preserved

#### Scenario: Dotted declarations retain their placement
- **GIVEN** auxiliary settings are expressed through quoted or dotted keys rather than section headers
- **WHEN** a field changes or is missing
- **THEN** replacements remain beside their original declarations and missing sibling assignments use the same valid logical context
- **AND** no duplicate table is declared

#### Scenario: Wholly absent sections are appended
- **GIVEN** agent, embeddings or graph sections are absent from a supported legacy file
- **WHEN** the helper must add explicit settings
- **THEN** wholly absent generated sections are appended in agent, embeddings, graph_memory order
- **AND** agent is omitted when no agent fields can be inferred
- **AND** graph is not enabled merely because its section was added

### Requirement: Verify edited output before publication

The helper SHALL reparse the complete edited suggestion and compare its active values with the intended migration before stdout publication. Unmappable edits, invalid TOML or semantic mismatches SHALL fail safely without a whole-file reserialization fallback.

#### Scenario: Source editing preserves migration semantics
- **GIVEN** supported legacy input with inherited connections and explicit service settings
- **WHEN** the helper has built its edited suggestion
- **THEN** its parsed active configuration equals the intended migration's semantic values
- **AND** preserved deprecated comments do not restore any rejected active setting

#### Scenario: Unverifiable edit publishes nothing
- **GIVEN** a source-mapping or rendering fault would create duplicate tables, attach a field to the wrong section or change an unrelated value
- **WHEN** the helper verifies the candidate
- **THEN** it exits 1 with empty stdout and a fixed value-free stderr explanation
- **AND** it does not fall back to a reformatted whole-file serialization
