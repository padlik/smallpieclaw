# provider-model-catalog Specification

## Purpose

Define provider-connected discovery, persistent catalog state, explicit model selection, run admission, migration, and provider metadata policy.

## Requirements

### Requirement: Provider connections and canonical model identity

The application SHALL accept `[providers.<connection-id>]` entries containing only `type`, optional `api_key` source, `base_url`, `request_timeout`, and optional literal `models_dev_provider`, with adapters `openai`, `anthropic`, `google`, and cloud-only `ollama`, and no per-model entries, generation tuning, or retry settings. A selector SHALL be `<connection-id>/<upstream-id>`, split only at the first slash; both parts MUST be non-empty and used exactly as supplied; display names SHALL NOT be selectors. `models_dev_provider` SHALL be a nonempty string, validated without network access; an unknown catalog ID SHALL leave enrichment undefined and SHALL NOT reroute inference.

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

#### Scenario: Catalog override does not require the catalog to be reachable
- **GIVEN** a connection specifies a nonempty unknown `models_dev_provider`
- **WHEN** startup validates configuration without a public cache or network
- **THEN** the connection remains usable with undefined enrichment
- **AND** no endpoint or model identity is substituted

### Requirement: Cloud Ollama is restricted to the official service

The application SHALL accept Ollama only at the official HTTPS origin `https://ollama.com`, require its credential, normalize API path joining exactly once, and SHALL NOT forward its credential to another origin.

#### Scenario: Non-cloud Ollama endpoint is rejected
- **GIVEN** an Ollama connection names localhost, a LAN host, a self-hosted host, or any non-official origin
- **WHEN** configuration is validated
- **THEN** startup reports an actionable cloud-only endpoint error
- **AND** no discovery or inference request is sent

#### Scenario: Cloud discovery and inference use one origin
- **GIVEN** a valid authenticated cloud Ollama connection
- **WHEN** discovery and inference run
- **THEN** discovery uses `/api/tags` and inference uses the adapter-correct path on `https://ollama.com`
- **AND** neither request contains a duplicated `/api/api` path

#### Scenario: Missing Ollama credential is rejected
- **GIVEN** an official-cloud Ollama connection has no valid credential source
- **WHEN** configuration is validated
- **THEN** startup reports an actionable credential error
- **AND** no unauthenticated discovery/inference request is sent

### Requirement: Provider inventory refresh is complete and atomic

Bootstrap discovery and `/models` refresh SHALL query every configured connection using all supported pages and atomically replace that provider's advisory-cache candidates only with a validated complete response, including a valid empty one. A failed, malformed, or incomplete response SHALL keep its last-good candidates marked stale while other providers update. Refresh SHALL change only the cache. No fingerprint, configuration generation, or catalog revision SHALL gate refresh results.

#### Scenario: Complete pagination replaces inventory
- **GIVEN** a provider returns multiple pages and all pages validate
- **WHEN** refresh completes
- **THEN** the cache replaces that provider's candidates with the union of all pages
- **AND** the provider is marked fresh

#### Scenario: Failed refresh preserves stale inventory
- **GIVEN** a provider has last-good candidates and its refresh fails or ends on an incomplete page
- **WHEN** refresh completes
- **THEN** the prior candidates remain listed and visibly stale
- **AND** no partial response replaces them, while other providers' successful results are committed

#### Scenario: Valid empty inventory removes prior models
- **GIVEN** all pages of a successful provider response validate and contain no models
- **AND** the active selection names a model of that provider
- **WHEN** refresh commits
- **THEN** that provider's cached candidates become empty
- **AND** the active selection and saved preference are unchanged and remain usable for later admissions

#### Scenario: Late refresh cannot restore a deleted provider
- **GIVEN** a connection was removed from `config.toml` and the daemon restarted
- **AND** the cache still holds that connection's old candidates
- **WHEN** `/models` lists or refreshes candidates
- **THEN** the removed connection's candidates are not listed and are dropped from the next cache write
- **AND** no refresh result for it is committed

#### Scenario: Refresh changes only the cache
- **GIVEN** a refresh runs, whether it commits or fails
- **WHEN** it completes
- **THEN** connections, the saved preference, the active selection, run targets, and running work SHALL be unchanged

#### Scenario: Display-name whitespace does not invalidate the inventory
- **GIVEN** a provider's complete response contains a candidate whose provider-reported display text has leading or trailing whitespace, or is blank after trimming
- **AND** every candidate identity is well formed and no provider-supplied text contains the resolved credential
- **WHEN** refresh completes
- **THEN** the display text is shown trimmed, or as the exact raw upstream ID when blank
- **AND** the complete inventory is committed fresh with every candidate retained
- **AND** the candidate's canonical and upstream IDs are exactly as the provider reported them, never trimmed or normalized
- **AND** a malformed candidate identity or any provider text containing the resolved credential still fails the whole refresh and keeps the last-good candidates stale

### Requirement: Managed settings separate remembered selection from active selection

The durable selection preference SHALL be `model_selection_file` (`$XDG_CONFIG_HOME/<agent>/model-selection.toml`) holding exactly one deliberate selector as `model = "<connection-id>/<upstream-id>"`. Only a deliberate `/models` selection SHALL write it, by temporary file and atomic replace, before the new active selection is published. The active selection SHALL be held in memory and an automatic choice SHALL NOT be persisted.

#### Scenario: Saved model is absent at startup
- **GIVEN** the preference saves `openai-prod/gpt-x`, connection `openai-prod` is configured, and the cache has no `openai-prod/gpt-x` candidate
- **WHEN** startup restores state
- **THEN** `openai-prod/gpt-x` is the active selection
- **AND** no discovery request is made and all commands remain available

#### Scenario: No saved selection leaves service commands available
- **GIVEN** no preference file exists
- **WHEN** startup completes, whether or not a candidate could be chosen automatically
- **THEN** daemon and commands remain available
- **AND** no preference file is created

#### Scenario: Corrupt settings are preserved
- **GIVEN** the preference file exists but cannot be read or parsed, and the cache contains candidates
- **WHEN** startup completes
- **THEN** no active selection exists, no cached candidate is chosen, and no bootstrap discovery runs
- **AND** the file bytes are unchanged and an actionable notice that does not reveal file content is reported
- **AND** commands and valid explicit model requests remain available

#### Scenario: Selection write fails
- **GIVEN** a model is deliberately selected while the preference cannot be written
- **WHEN** persistence fails
- **THEN** the prior active selection remains active and the preference keeps its prior bytes
- **AND** the operator receives a failure rather than a false success

#### Scenario: Deliberate selection is persisted before it is published
- **GIVEN** an operator deliberately selects a model in `/models`
- **WHEN** the selection is processed
- **THEN** the preference file is atomically replaced with that selector first
- **AND** only then does the active selection change and success get reported

#### Scenario: Deliberate selection recovers a corrupt preference
- **GIVEN** the preference is corrupt and selection is unavailable
- **WHEN** the operator deliberately selects a model in `/models`
- **THEN** the preference is atomically replaced and the selection becomes active immediately without a restart

#### Scenario: Preference and cache hold no credentials or provider data
- **GIVEN** the selection preference or the cache is written
- **WHEN** its contents are inspected
- **THEN** neither SHALL contain credentials, credential references, endpoint URLs, raw responses, or error bodies

#### Scenario: Invalid preference is never overwritten automatically
- **GIVEN** the preference is unreadable, unparseable, or invalid
- **WHEN** startup or any automatic or runtime process runs
- **THEN** the active selection is unavailable and the preference SHALL NOT be overwritten
- **AND** only a deliberate selection SHALL replace it, atomically and without a restart

### Requirement: Selection, refresh, and admission are serialized safely

`/models` callbacks SHALL carry opaque tokens of at most 64 bytes resolving server-side to render-captured selectors; expired or unknown tokens SHALL change nothing. Deliberate selection SHALL check only selector shape and configured connection, not cache membership. Selection and refresh SHALL serialize without partial publication; refresh SHALL NOT overwrite selection or preference. Prompt and tool consumers SHALL share a view distinguishing a run's pinned target from future active selection.

#### Scenario: Concurrent refresh and selection do not lose selection
- **GIVEN** a refresh and a deliberate model selection overlap
- **WHEN** both operations complete
- **THEN** the deliberate selection remains active and persisted
- **AND** the cache contains the refresh result

#### Scenario: Expired callback is revalidated
- **GIVEN** a `/models` callback token has expired or is unknown
- **WHEN** the callback is used
- **THEN** no selection or preference changes
- **AND** the user is told to reopen `/models`

#### Scenario: Current-run model remains discoverable to prompt consumers
- **GIVEN** refresh removed a model pinned by a running task
- **WHEN** `prompt_builder`, the alternate prompt loader, or tool descriptions query the shared view
- **THEN** all use the same view
- **AND** show the pinned run target separately from the future active selection
- **AND** reveal no credentials or credential references

#### Scenario: Shared registry reports metadata state without promising callability
- **GIVEN** cached display data shows known, unknown, or stale values
- **WHEN** prompt builder, the alternate loader, or tool model descriptions render the shared view
- **THEN** each presents them as advisory discovery data with active and pinned identity, without provenance labels
- **AND** none claims that catalog presence guarantees account callability or gates a request

#### Scenario: Callback for a candidate removed by a later refresh still selects
- **GIVEN** a valid unexpired token names a candidate that a later refresh removed from the cache
- **WHEN** the callback is used
- **THEN** the captured selector is selected and persisted, because the cache is not a whitelist

#### Scenario: Catalog presence does not promise account callability
- **GIVEN** a model appears in the catalog
- **WHEN** any consumer presents or uses it
- **THEN** catalog presence SHALL NOT be presented as a promise that the account can call the model

### Requirement: Embeddings and graph extraction remain explicit exceptions

Embeddings SHALL be configured only by `[embeddings]` `provider`, `base_url`, `api_key`, and `model`, and graph extraction only by `[graph_memory]` `extraction_provider`, `extraction_base_url`, `extraction_api_key`, and `extraction_model`, all required when graph memory is enabled. Neither SHALL inherit from a chat connection, chat selection, the cache, or the other service. A missing or invalid value SHALL degrade only the affected service with an actionable warning and SHALL NOT stop the bot.

#### Scenario: Missing embedding configuration degrades without stopping bot
- **GIVEN** an `[embeddings]` field is missing or invalid
- **WHEN** application startup completes
- **THEN** the bot remains operational with indexing degraded
- **AND** graph memory, which needs vectors, is disabled with an actionable warning

#### Scenario: Invalid graph extraction prerequisites disable graph only
- **GIVEN** graph memory is enabled and an extraction field is missing or invalid
- **WHEN** startup validates graph configuration
- **THEN** it warns actionably and disables graph memory alone
- **AND** chat, indexing, and commands remain available and no model is inferred from a chat connection, main selection, or catalog entry

#### Scenario: Live backfill fails on invalid prerequisites
- **GIVEN** the extraction or embedding configuration is invalid for a live backfill
- **WHEN** backfill validates it
- **THEN** it fails actionably before any database construction or write

#### Scenario: Graph request exceeds fixed allowance
- **GIVEN** a graph extraction input is large
- **WHEN** the extraction is attempted
- **THEN** it is sent with the fixed 1024 cap and no local fit check
- **AND** a provider rejection fails only that extraction, the cap is not reduced, and the bot remains available

#### Scenario: Graph output ceiling is known below fixed allowance
- **GIVEN** cached display data reports an output limit below 1024 for the extraction upstream model
- **WHEN** graph memory starts
- **THEN** graph is not disabled because no catalog data is consulted
- **AND** any provider rejection is handled by existing graph failure handling

#### Scenario: Unknown graph capacity is not fabricated
- **GIVEN** the provider rejects a graph extraction request
- **WHEN** graph extraction fails
- **THEN** existing graph failure resilience handles the failure
- **AND** no model fallback is attempted

#### Scenario: Reasoning adapter strips unsupported graph temperature
- **GIVEN** graph uses its fixed temperature `0.1` with an adapter that rejects sampling fields
- **WHEN** the adapter prepares the graph request
- **THEN** it strips unsupported temperature per existing compatibility behavior
- **AND** it does not select another model

#### Scenario: Google discovery fields do not imply capabilities
- **GIVEN** a Google model lists resource names and supported generation methods
- **WHEN** graph extraction uses that upstream model
- **THEN** those fields infer no capability or token cap
- **AND** an unsupported request fails safely through actual provider validation with no alternate model

#### Scenario: Matching chat provider is not inherited
- **GIVEN** a chat connection of type `openai` defines a credential and endpoint
- **AND** `[embeddings]` uses provider `openai` but omits `api_key`
- **WHEN** the embedding client initializes
- **THEN** the chat connection's credential and endpoint are not used
- **AND** indexing is degraded with an actionable missing-field warning

#### Scenario: Graph vectors use the shared embedding service
- **GIVEN** graph memory and indexing are both enabled with valid configuration
- **WHEN** graph memory embeds an entity
- **THEN** it uses the configured `[embeddings]` service and not the graph extraction connection

#### Scenario: No separate graph embedding configuration exists
- **GIVEN** configuration is loaded, whether graph memory is enabled or disabled
- **WHEN** configuration is validated
- **THEN** no graph-specific embedding provider, endpoint, credential, or model setting SHALL exist
- **AND** graph vectors SHALL use the shared embedding service

### Requirement: Graph extraction resolves its model independently of main selection

Graph extraction SHALL build its target only from its own `[graph_memory]` extraction configuration and SHALL NOT read, require, gate on, or change the main selection, the preference, or the cache. Ordinary and scheduled admission SHALL NOT reach the graph extraction target. Each graph component start or backfill invocation SHALL resolve its configuration once; each extraction SHALL build its own owned client from it and close it in `finally` on success, failure, or cancellation.

#### Scenario: Graph resolves without a main selection
- **GIVEN** the main selection is unset, corrupt, or changing, and the cache is empty
- **WHEN** graph memory starts with valid extraction configuration
- **THEN** graph extraction is available
- **AND** the main selection and preference are unchanged

#### Scenario: Selector is exact and never inferred
- **GIVEN** `extraction_model` is a padded or differently cased upstream ID
- **WHEN** graph extraction runs
- **THEN** the exact configured value is sent to the provider
- **AND** no default, first, cached, or main model is used

#### Scenario: One pin with per-call owned clients
- **GIVEN** graph memory or a backfill invocation is running
- **WHEN** extractions succeed, fail, or are cancelled
- **THEN** each extraction uses its own client built from the same resolved configuration and closed in `finally`
- **AND** no component-long shared chat client is created

#### Scenario: Rechecks occur only inside resolution
- **GIVEN** graph memory is running and the main selection changes, the cache is refreshed, or a credential is rotated
- **WHEN** later extractions run
- **THEN** no catalog, selection, or connection recheck occurs and unrelated main changes never fail graph
- **AND** a provider rejection uses existing graph failure handling with no re-resolution or fallback

#### Scenario: Other paths cannot reach graph resolution
- **GIVEN** a tool, prompt, Telegram, spawn, or scheduler path
- **WHEN** it requests a model
- **THEN** it can only use ordinary or scheduled admission

### Requirement: Graph shutdown preserves active writer dependencies

Successful graph shutdown SHALL flush buffered work and await writer termination before closing its store or worker-used dependencies. The finite join timeout SHALL remain a waiting limit. If the writer remains alive, stopping SHALL fail explicitly without indefinite waiting. The production shutdown owner SHALL report failure, retain worker-used resources, and not claim success. Catching a stop failure SHALL NOT permit dependent teardown.

#### Scenario: Completed drain precedes dependent teardown
- **GIVEN** a graph writer has buffered extraction work
- **WHEN** shutdown flushes the work and the writer terminates within the finite join timeout
- **THEN** buffered work is drained and writer termination precedes closing the store or its worker-used dependencies

#### Scenario: Stop timeout retains active writer dependencies
- **GIVEN** a graph extraction is blocked
- **WHEN** the finite join timeout expires with the writer still alive
- **THEN** stopping fails explicitly without switching to an indefinite wait
- **AND** the production shutdown owner reports failure, keeps the store and worker-used dependencies open, and does not claim successful shutdown

### Requirement: Chat provider connections are fixed for the process lifetime

Chat provider connections SHALL be parsed once at startup into an immutable map that is not changed until the process restarts. Discovery, selection, admission, and runtime construction SHALL use only that map. No live connection replacement, hot reload, connection fingerprint, or configuration generation SHALL exist.

#### Scenario: Edited connection takes effect only after restart
- **GIVEN** the daemon is running and the operator edits `[providers.openai-prod]` `base_url` in `config.toml`
- **WHEN** a refresh or a new run admission happens before restart
- **THEN** the original `base_url` is still used
- **AND** after restart the edited value is used

#### Scenario: Unknown connection in a selector fails locally
- **GIVEN** no connection `staging` is configured
- **WHEN** selector `staging/gpt-x` is resolved
- **THEN** it fails locally with an actionable unknown-connection error
- **AND** no provider request is sent

### Requirement: Discovered catalog is an advisory disposable cache

Discovered candidates SHALL be stored only in the disposable cache resolved as `models_cache_file` (`$XDG_CACHE_HOME/<agent>/models-cache.json`), holding canonical candidate IDs, per-provider fresh/stale status, and provider-reported display data. The cache SHALL NOT be a whitelist: admission, selection, scheduling, and graph extraction SHALL NOT require membership. Cache writes SHALL be atomic and best-effort.

#### Scenario: Uncached explicit model is admitted
- **GIVEN** connection `openai-prod` is configured and the cache is empty
- **WHEN** a request names `openai-prod/gpt-new`
- **THEN** the run is pinned to `openai-prod/gpt-new` and the provider receives upstream `gpt-new`

#### Scenario: Corrupt cache is treated as absent
- **GIVEN** the cache file cannot be read or parsed
- **WHEN** startup or `/models` reads it
- **THEN** it is treated as having no candidates and an actionable notice is reported
- **AND** commands remain available

#### Scenario: Cache write failure is not fatal
- **GIVEN** a refresh succeeds but the cache cannot be written
- **WHEN** the write fails
- **THEN** the operator is told the cache was not saved
- **AND** the preference, active selection, and running work are unchanged

### Requirement: Discovered metadata never gates requests

Discovered and publicly enriched capability or limit values, including false or unknown vision or tool-calling support, SHALL NOT block image or tool requests to a pinned model. Genuine adapter or protocol limitations and provider errors SHALL still apply. Provider discovery itself SHALL remain provider-only; the registry refresh SHALL independently obtain advisory public enrichment as defined below. Enriched limits/temperature SHALL NOT introduce fit checks, output-cap changes, sampling policy or model-dependent compaction.

#### Scenario: Discovered false vision does not block an image
- **GIVEN** the cache records `vision=false` for the pinned model
- **WHEN** an image-bearing request is sent through an adapter that can encode images
- **THEN** the request is sent to the pinned model
- **AND** any provider rejection is reported as a normal failure without switching models

#### Scenario: Unknown tool support does not disable native tools
- **GIVEN** the cache records tool calling as false or unknown for the pinned model
- **WHEN** a request is prepared
- **THEN** native tool calling is attempted under the existing native-first path

#### Scenario: No public metadata request is made
- **GIVEN** provider discovery runs for every configured provider
- **WHEN** provider discovery itself completes
- **THEN** it has made no request to `models.dev` or any other supplement service
- **AND** the provider inventory cache stores no supplement record or provenance label

#### Scenario: Public metadata is outside provider discovery
- **GIVEN** registry refresh runs for several configured providers
- **WHEN** provider inventories and enrichment are obtained
- **THEN** provider discovery contacts only its own endpoints
- **AND** one independent credential-free public catalog fetch serves the refresh, without adding supplement records to the provider inventory cache

### Requirement: Startup uses the saved selection or a deterministic in-memory choice

Startup SHALL load the preference and the cache independently. A saved selector with valid shape and a configured connection SHALL become active without a cache check. Without a preference file, the first candidate in ascending ordinal canonical-ID order SHALL become active in memory only. A saved selector with invalid shape or an unknown connection SHALL be reported actionably and SHALL leave the selection unset, without an automatic choice.

#### Scenario: Cached candidates choose the first canonical ID without saving
- **GIVEN** no preference file exists and the cache holds `b-conn/model-1` and `a-conn/model-9`
- **WHEN** startup completes
- **THEN** `a-conn/model-9` is active
- **AND** no preference file is created and no discovery runs

#### Scenario: Unsaved automatic choice is re-derived on the next start
- **GIVEN** a previous run chose a model automatically and no deliberate selection was made
- **WHEN** the daemon restarts
- **THEN** the active selection is derived again from the cache

#### Scenario: Invalid saved selector does not become an automatic choice
- **GIVEN** the preference saves `staging/gpt-x`, no connection `staging` is configured, and the cache has candidates
- **WHEN** startup completes
- **THEN** the operator receives an actionable notice naming the selector problem
- **AND** no active selection exists and no cached candidate is chosen

### Requirement: Startup discovery runs only when nothing is known

Discovery SHALL run automatically at startup exactly once, and only when no preference file exists and the cache has no candidates. Otherwise startup SHALL perform no discovery. When no active selection results, commands and explicit model requests SHALL remain available and implicit model requests SHALL fail locally with an actionable missing-selection message.

#### Scenario: First run bootstraps discovery once
- **GIVEN** no preference file exists and the cache is absent
- **WHEN** startup runs
- **THEN** one discovery of every configured provider runs and its result is written to the cache
- **AND** the first discovered candidate in canonical-ID order is active in memory only

#### Scenario: Saved selection skips bootstrap
- **GIVEN** a valid preference exists and the cache is absent
- **WHEN** startup runs
- **THEN** no discovery request is made

#### Scenario: All providers fail during bootstrap
- **GIVEN** no preference file and no cache exist, and every provider discovery fails or returns no candidates
- **WHEN** startup completes
- **THEN** no active selection exists and `/models` and other commands remain available
- **AND** an implicit model request fails locally telling the operator to select a model with `/models`
- **AND** a request naming a configured connection's model still runs

### Requirement: Explicit selectors need neither a main selection nor cache membership

An explicit selector from an ordinary, on-demand, plan, diagnostic, or scheduled request SHALL be resolved directly against the fixed connection map and SHALL require neither an active main selection nor cache membership. A request without a selector SHALL snapshot the active main selection at admission and SHALL fail locally with an actionable missing-selection error when none exists. Malformed selectors and unknown connections SHALL fail locally before provider I/O.

#### Scenario: Explicit request without a main selection
- **GIVEN** no active main selection exists
- **WHEN** an on-demand, plan, or diagnostic request names `openai-prod/gpt-x` on configured connection `openai-prod`
- **THEN** the run is admitted and pinned to that target

#### Scenario: Implicit request without a main selection
- **GIVEN** no active main selection exists
- **WHEN** an **operator turn** or a spawn without a selector is admitted
- **THEN** admission fails locally with guidance to select a model with `/models`
- **AND** no provider request is sent

#### Scenario: Ordinary explicit selectors remain strict
- **GIVEN** an on-demand, plan, or diagnostic request supplies a selector with a padded connection part that is not configured, an unconfigured alias, a blank or malformed shape, or an unknown connection
- **WHEN** admission runs
- **THEN** it fails for unknown connection or malformed shape without substituting main and without scheduled handling
- **AND** a configured connection with a non-empty padded upstream part is not rejected locally for upstream whitespace

#### Scenario: On-demand and plan admission failures are contained
- **GIVEN** on-demand spawn or a plan step names a malformed selector or unknown connection
- **WHEN** admission fails
- **THEN** spawn returns an actionable tool error or the plan records its failed step
- **AND** neither changes scheduler or sub-agent context ownership

### Requirement: Run admission pins one immutable target without fallback

Every run SHALL be admitted exactly once, resolving the connection credential once and pinning one immutable target of connection, endpoint, adapter, and exact upstream ID for the whole run. Later selection changes or refreshes SHALL NOT change it, and runtime construction SHALL NOT re-admit. A well-formed upstream ID on a configured connection SHALL be sent even when undiscovered; provider rejection SHALL be a normal failure with no fallback, substitution, or retry on another model. Explicit checkpoint resume SHALL be a newly admitted execution using the current active selection, not a restoration of the original client's pin; its trace and saved logical-request state SHALL remain continuous.

#### Scenario: Unknown upstream is attempted and rejection is not hidden
- **GIVEN** connection `openai-prod` is configured
- **WHEN** a run names `openai-prod/does-not-exist` and the provider rejects it
- **THEN** the rejection is reported as a normal run failure
- **AND** no other model is tried

#### Scenario: Selection change does not affect a running task
- **GIVEN** a run is pinned to `openai-prod/gpt-x`
- **WHEN** the operator selects `anthropic-main/claude-y` during the run
- **THEN** the running task keeps `openai-prod/gpt-x`
- **AND** new implicit admissions use `anthropic-main/claude-y`

#### Scenario: Refresh does not affect a running task
- **GIVEN** a run is pinned to a model and refresh removes that model from the cache
- **WHEN** the run makes its next provider call
- **THEN** it uses the same pinned connection and upstream ID

#### Scenario: Resumed execution keeps its newly admitted target
- **GIVEN** a checkpoint created with `a/model` resumes on active `b/model`
- **WHEN** selection later changes to `c/model` or discovery removes `b/model`
- **THEN** all requests in that resumed execution remain pinned to `b/model`
- **AND** admission occurs once and resume changes neither active selection nor preference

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

### Requirement: Obsolete agent model and context keys are rejected

Configuration validation SHALL reject `[agent]` `default_model`, `background_model`, `fallback_model`, `fallback_models`, `ctx_max_tokens`, and `diagnose_empty_responses` with an actionable error naming the key and its replacement or removal, and SHALL NOT ignore or reinterpret them. Rejection of `diagnose_empty_responses` SHALL use the existing removed-field validation with fixed guidance to remove the key because empty-response diagnostics were removed, and SHALL NOT change how other unknown keys are handled.

#### Scenario: Obsolete agent selector is rejected
- **GIVEN** configuration contains `agent.default_model`, `agent.background_model`, `agent.fallback_model`, or `agent.fallback_models`
- **WHEN** configuration is validated
- **THEN** it reports an actionable error pointing to `/models` and does not infer a selection

#### Scenario: Obsolete context limit is rejected
- **GIVEN** configuration contains `agent.ctx_max_tokens`
- **WHEN** configuration is validated
- **THEN** it reports an actionable error directing the operator to `agent.compaction_threshold_tokens`

#### Scenario: Retired empty-response diagnostics key is rejected
- **GIVEN** configuration contains `agent.diagnose_empty_responses` with any value
- **WHEN** configuration is validated
- **THEN** startup fails with an error naming the key and telling the operator to remove it because diagnostics were removed
- **AND** the key is not ignored, no diagnostic runs, and context monitoring and empty-response classification and retries are unaffected

### Requirement: Provider connections accept only connection fields

Configuration validation SHALL reject any `[providers.<connection-id>]` field other than `type`, `api_key`, `base_url`, `request_timeout`, and `models_dev_provider`, including `max_tokens`, `temperature`, `top_p`, `model`, `max_retries`, `retry_delay`, and `retries`, with an actionable error naming the field path. The catalog override SHALL reject non-string, empty and whitespace-only values locally.

#### Scenario: Provider generation or retry field is rejected
- **GIVEN** `[providers.openai-prod]` contains `temperature`, `model`, or `max_retries`
- **WHEN** configuration is validated
- **THEN** it reports the field path and the five supported fields, with retries under `[agent]`

#### Scenario: Catalog override is malformed
- **GIVEN** `[providers.openai-prod].models_dev_provider` is empty, whitespace-only or not a string
- **WHEN** configuration is validated
- **THEN** it reports that field path before any network request

### Requirement: Graph startup and live backfill validate their own configuration before side effects

Startup SHALL validate graph extraction configuration, its credential reference, and the embedding configuration before graph database setup, without depending on discovery. Live backfill SHALL validate the same before constructing any database and SHALL NOT read the cache or preference, discover, or write either file. Dry run SHALL resolve no credential and create no client, database, embedding, or inference.

#### Scenario: Startup validates without discovery
- **GIVEN** every provider discovery fails or the cache is absent
- **WHEN** startup initializes graph memory with valid extraction and embedding configuration
- **THEN** graph memory starts and no main selection is required

#### Scenario: Invalid configuration creates no database
- **GIVEN** an extraction or embedding field is invalid
- **WHEN** startup or live backfill validates prerequisites
- **THEN** it fails actionably before graph database construction and no database file is created or written

#### Scenario: Live backfill uses no catalog state
- **GIVEN** a standalone live backfill with valid configuration
- **WHEN** it runs
- **THEN** it performs no discovery and reads or writes neither the cache nor the preference

#### Scenario: Dry run touches nothing
- **GIVEN** a backfill dry run
- **WHEN** it executes
- **THEN** it resolves no credential and creates no client, database, embedding, or inference, and reads only input and state

### Requirement: Credentials never leak through catalog state

Credentials SHALL resolve only for their owning connection or service and SHALL NOT appear in the cache, the preference, prompts, Telegram output, errors, logs, or object representations, and each credential SHALL be sent only to its own endpoint.

#### Scenario: Credentials do not leak into catalog files
- **GIVEN** connections and services use vault references and resolved secrets
- **WHEN** discovery, selection, and admission complete
- **THEN** neither the cache nor the preference contains a secret, credential reference, or endpoint URL
- **AND** errors and logs about selectors and providers are redacted

#### Scenario: Endpoint keys stay isolated
- **GIVEN** connections `a` and `b` have different credentials and endpoints
- **WHEN** a run pinned to `a/model` sends a request
- **THEN** only `a`'s credential is sent and only to `a`'s endpoint

### Requirement: Resume admits the active model while preserving recovery safety

A checkpoint SHALL resume on the active model admitted once for that execution, without historical-model equality. Recovery SHALL preserve validation, ownership, attempt accounting, completed results, pre-send snapshot preservation and retirement as specified below. Client cleanup and cancellation SHALL retain existing ownership. A model change SHALL be announced under `llm-error-recovery`.

#### Scenario: Checkpoint resume uses the active model and does not replay tools
- **GIVEN** a run pinned to `a/model` was checkpointed after completed tool calls and active selection is now `b/model`
- **WHEN** the checkpoint is resumed
- **THEN** the resumed request uses newly admitted `b/model` and saved attempt state, without resetting counters
- **AND** no completed tool is re-executed and active selection/preference remain unchanged
- **AND** the historical connection SHALL NOT need to remain configured, and the automatic budget SHALL NOT be refilled
- **AND** only the new target's own credential SHALL reach its endpoint

#### Scenario: Active-model handoff retains recovery validation
- **GIVEN** an explicit resume on a different active model
- **WHEN** recovery validates and restores the saved task
- **THEN** checkpoint/history/type/trace validation and process-local ownership SHALL remain enforced
- **AND** historical checkpoint identity SHALL NOT be rewritten or pre-send snapshot preservation weakened to accommodate the target change

#### Scenario: Cancellation is not a model failure
- **GIVEN** a pinned run is cancelled during a provider call
- **WHEN** cancellation propagates
- **THEN** the run's client is closed by its owner and no error classification or checkpoint is produced

#### Scenario: Existing native history crosses supported adapters without replay
- **GIVEN** a checkpoint includes completed native tool calls/results and the new active target uses a supported different adapter
- **WHEN** the saved task continues through existing serialization or local pre-send native-to-JSON conversion
- **THEN** preserved tool results reach the selected target in its supported representation without executing completed tools
- **AND** local conversion does not consume an outbound attempt or reset its saved state

#### Scenario: Unsupported saved input does not trigger model fallback
- **GIVEN** a valid checkpoint and an admitted active model that rejects its context, images or tool history
- **WHEN** request preparation or provider execution fails
- **THEN** existing sanitized failure handling applies without alternate-model selection or task restart
- **AND** a pre-send failure preserves the original snapshot unchanged, while an actual send retires that exact snapshot before transport
- **AND** retirement SHALL occur immediately before actual transport send

#### Scenario: Retirement failure blocks cross-model send
- **GIVEN** a resumed checkpoint changes on disk or its exact-snapshot retirement fails
- **WHEN** the new target is about to send
- **THEN** no provider request is transmitted and the saved file is not overwritten
- **AND** the run releases its client and ownership under existing cleanup

#### Scenario: New post-send failure records the new model only when eligible
- **GIVEN** a checkpoint from `a/model` resumes on `b/model` and its exact snapshot is retired before send
- **WHEN** the sent request fails retryably with checkpoint writing enabled for an eligible run
- **THEN** any fresh checkpoint records `b/model` with the updated saved attempt state
- **AND** a non-retryable post-send failure does not resurrect the retired `a/model` snapshot

### Requirement: Catalog association and model matching are exact

All four adapters SHALL enrich by models.dev provider plus exact upstream ID. Explicit `models_dev_provider` SHALL win; otherwise use official endpoint recognition or a unique exact normalized catalog API URL under the design's URL rules. Unmatched, templated or ambiguous endpoints and absent models SHALL remain undefined. Cross-provider search, canonical fallback, suffix stripping and fuzzy matching SHALL NOT occur.

#### Scenario: Official endpoint recognition uses explicit API roots
- **GIVEN** no catalog override and an effective HTTPS endpoint on port 443, whether implicit or explicit
- **WHEN** its host and root path match a row below, with an optional trailing slash
- **THEN** the corresponding catalog identity is used

| Exact host | Allowed root paths | Catalog ID |
| --- | --- | --- |
| api.openai.com | empty, /v1 | openai |
| api.anthropic.com | empty, /v1 | anthropic |
| generativelanguage.googleapis.com | empty, /v1beta, /v1beta/openai | google |
| ollama.com | empty, /api, /v1 | ollama-cloud |

#### Scenario: Endpoint normalization does not guess identity
- **GIVEN** a connection with or without an explicit base_url
- **WHEN** automatic association resolves its endpoint
- **THEN** it uses the adapter's effective endpoint when base_url is omitted, normalizing only scheme/host case, default port and trailing slash
- **AND** userinfo, query, fragment, insecure official lookalikes, subdomain-substring matches and redirect destinations do not establish association
- **AND** meaningful path segments and nondefault ports are not discarded to manufacture a match

#### Scenario: Same model name differs across provider catalogs
- **GIVEN** Ollama Cloud and Cortecs advertise different controls for `deepseek-v4.1-flash`
- **WHEN** official-cloud Ollama enriches that exact model
- **THEN** only `ollama-cloud` metadata is used
- **AND** the Cortecs effort list is not copied

#### Scenario: Custom proxy explicitly identifies its catalog
- **GIVEN** a private proxy connection specifies `models_dev_provider = "deepseek"`
- **WHEN** its exact model ID is enriched
- **THEN** only the deepseek catalog entry is used if present
- **AND** inference continues using the configured proxy and its owning credential

#### Scenario: Ambiguous endpoint or model mismatch is not guessed
- **GIVEN** an endpoint matches two public providers, or only a suffixed version of the upstream ID exists
- **WHEN** enrichment resolves without an override
- **THEN** conflicting or non-exact matches supply no metadata
- **AND** selection and ordinary admission remain available with effective default effort

#### Scenario: Override absence does not fall back
- **GIVEN** an explicit catalog override does not exist in the current snapshot
- **WHEN** enrichment resolves a connection whose URL could otherwise match
- **THEN** no supplemental metadata is applied

### Requirement: Effective metadata fills unknown provider information only

One immutable effective view SHALL fill unknown provider fields from exact supplemental matches: context/input/output limits, modalities, tools, reasoning/controls and temperature support, never pricing. Known provider values, including false, SHALL win; reasoning=false SHALL suppress supplemental controls. Invalid/missing optional fields SHALL remain unknown. All catalog consumers SHALL share the view; source records SHALL stay separate.

#### Scenario: Provider false takes precedence
- **GIVEN** a provider reports vision=false and models.dev reports image input support
- **WHEN** effective metadata is presented
- **THEN** vision remains false
- **AND** unrelated unknown limits can still be enriched

#### Scenario: Unknown fields gain advisory information
- **GIVEN** provider metadata lacks context, tools and temperature information
- **WHEN** the exact matched catalog provides them
- **THEN** Telegram, prompts and tool descriptions use the same enriched advisory values
- **AND** no price is displayed or stored by the enrichment cache

#### Scenario: Provider reasoning false suppresses supplemental choices
- **GIVEN** provider metadata reports reasoning=false and models.dev advertises effort levels
- **WHEN** effective controls are computed
- **THEN** no nondefault effort is made effective from those conflicting levels

### Requirement: Public metadata cache and refresh are independent

The system SHALL merge a separate normalized/versioned public cache in memory with inventory. Existing refresh/bootstrap SHALL fetch at most one public snapshot, without new startup calls or polling. A fixed HTTPS URL and credential-free client SHALL enforce 16-MiB decoded network/cache bounds, a 15-second cooperative deadline and no redirects. Only validated snapshots SHALL publish atomically; conditional requests SHALL require a valid cached body.

#### Scenario: Public fetch and storage isolate connection information
- **GIVEN** several connections have credentials and private endpoints
- **WHEN** the public snapshot is fetched and normalized
- **THEN** configured connection names, private endpoints, model selections, user queries, secrets, cookies and authorization are not sent to models.dev
- **AND** public endpoint association data is stored only in the public cache, never provider inventory or preferences

#### Scenario: Public transport and cache bounds are enforced
- **GIVEN** a public response redirects, exceeds 16 MiB decoded, or exceeds the 15-second cooperative deadline
- **WHEN** refresh validates the response
- **THEN** it retains last-good data and logs only a safe warning
- **AND** oversized cache input is treated as absent and conditional requests require a valid cached body

#### Scenario: Refresh uses one public snapshot
- **GIVEN** several connections and models are configured
- **WHEN** the existing models refresh runs
- **THEN** at most one public catalog request supplies every connection's enrichment
- **AND** account credentials are sent only to their owning provider APIs

#### Scenario: Catalog outage preserves usable cached metadata
- **GIVEN** a valid last-good public snapshot exists
- **WHEN** its refresh fails, times out or returns invalid data
- **THEN** the prior metadata remains usable without an expiry cutoff
- **AND** only a sanitized warning is logged, without user warning, provider stale-state change or admission failure

#### Scenario: No public cache leaves enrichment unknown
- **GIVEN** no valid public cache exists and public refresh fails
- **WHEN** model information or a new request is obtained
- **THEN** supplemental fields remain undefined and effective effort is default
- **AND** ordinary model requests and provider discovery remain usable

#### Scenario: Successful catalog replacement removes old controls
- **GIVEN** a valid new public snapshot omits a previous model or option
- **WHEN** refresh publishes it
- **THEN** that old supplement is no longer applied to future views/admissions
- **AND** saved selections, effort intent and running pins remain unchanged

#### Scenario: Public cache persistence failure is warning-only
- **GIVEN** a public snapshot validates but its atomic cache write fails
- **WHEN** refresh completes
- **THEN** the valid in-memory snapshot remains usable
- **AND** prior file bytes remain intact and only a safe warning is logged

#### Scenario: Saved selection skips startup network as before
- **GIVEN** a valid saved model exists and the new public cache is absent
- **WHEN** startup completes
- **THEN** no extra discovery or models.dev request is triggered
- **AND** an explicit models refresh can later populate enrichment

### Requirement: Failed provider refresh keeps the specific failure code

When bootstrap discovery or a `/models` refresh fails for a provider, the refresh report, the provider's stale state shown by `/models`, and the logged warning MUST carry the specific discovery failure code instead of collapsing it into `discovery_failed`. `discovery_failed` MUST be used only for failures that carry no discovery code.

Feature: Provider model catalog
Rule: The operator and the agent can tell an authentication failure from a timeout or a malformed response without reading code.

#### Scenario: Unclassified failure keeps the generic code
- **GIVEN** discovery fails with an error that carries no discovery code
- **WHEN** refresh runs
- **THEN** the refresh report carries `discovery_failed`
- **AND** the logged warning carries the exception class as `error_type`

### Requirement: Discovery failure codes are enumerated

The specific discovery failure code MUST be one of `provider_request_failed`, `authentication_required`, `invalid_endpoint`, `invalid_response`, `invalid_pagination`, `pagination_cycle`, `pagination_limit`, `discovery_timeout`, `duplicate_model`, `unsupported_adapter`, `clock_failed`, `invalid_connection`, `incomplete_inventory`, `invalid_inventory`, `credential_resolution_failed`.

Feature: Provider model catalog

#### Scenario: Timeout is reported specifically
- **GIVEN** the provider listing exceeds the discovery budget
- **WHEN** refresh runs
- **THEN** the refresh report and the logged warning carry `discovery_timeout`

### Requirement: Discovery failure warnings carry HTTP facts without payloads

When the failure came from an HTTP response, the logged warning MUST carry `http_status` and the cause class. Discovery MUST NOT log the exception message, the response body or the request URL.

Feature: Provider model catalog

#### Scenario: Authentication failure is reported specifically
- **GIVEN** the `openai` provider returns HTTP 401 to the model listing request
- **WHEN** startup discovery runs
- **THEN** a WARNING record is stored with `provider = "openai"`, `error_type = "provider_request_failed"` and `http_status = 401`
- **AND** the record contains no request URL and no response body
- **AND** `/models` shows the `openai` provider as stale with code `provider_request_failed`
