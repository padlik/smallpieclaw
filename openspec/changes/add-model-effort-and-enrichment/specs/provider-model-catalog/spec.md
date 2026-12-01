## MODIFIED Requirements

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

## ADDED Requirements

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
