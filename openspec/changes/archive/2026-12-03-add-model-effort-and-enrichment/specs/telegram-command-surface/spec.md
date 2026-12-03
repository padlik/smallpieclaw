## MODIFIED Requirements

### Requirement: Public Telegram command discovery excludes removed and hidden commands

Telegram discovery and help SHALL expose supported public commands, including `/context`, existing `/models`, and `/effort`. Catalog interaction SHALL remain under `/models`; `/effort` configures reasoning controls and SHALL NOT add a duplicate catalog command or change hidden/advanced command visibility.

#### Scenario: Telegram command menu omits health and compress
- **WHEN** the interface registers commands during startup
- **THEN** the registered list excludes `/health` and `/compress`

#### Scenario: Help text omits health and compress
- **WHEN** an authorized user requests `/help`
- **THEN** help excludes `/health` and `/compress`
- **AND** help continues to list `/status` and `/reset`

#### Scenario: Telegram command menu includes context
- **WHEN** the interface registers commands during startup
- **THEN** the registered list includes `/context`
- **AND** excludes `/health` and `/compress`

#### Scenario: Help text includes context
- **WHEN** an authorized user requests `/help`
- **THEN** help includes `/context` and excludes `/health` and `/compress`
- **AND** help continues to list `/status` and `/reset`

#### Scenario: Existing model command remains the catalog entry point
- **WHEN** authorized command discovery and help are rendered
- **THEN** existing `/models` is the only catalog command
- **AND** unrelated command visibility is unchanged

#### Scenario: Effort is discoverable without another catalog command
- **WHEN** command discovery and help are rendered
- **THEN** `/effort` is listed as reasoning-control configuration
- **AND** `/models` remains the catalog refresh/selection entry point

## ADDED Requirements

### Requirement: Effort selection is authenticated and model-bound

Authorized `/effort` SHALL show model, saved/effective choice and future-run notice, offering default plus advertised encodable choices. Typed choices SHALL share validation without model switching or parameter injection. Default SHALL remain available with unknown controls/unsupported adapters. No model SHALL give `/models` guidance; no snapshot SHALL give its refresh guidance. No `/variant` alias or new refresh command SHALL be introduced.

#### Scenario: Bare command presents choices for the active model
- **GIVEN** a selected Ollama model advertises toggle and low/high/max
- **WHEN** an authorized operator runs `/effort`
- **THEN** the command shows the selected model, saved/effective effort and future-run notice
- **AND** offers default, toggle:on, toggle:off and exactly those named levels

#### Scenario: Typed choice uses the same controls
- **GIVEN** the active model advertises high but not extreme
- **WHEN** the operator sends `/effort extreme`
- **THEN** an actionable valid-choice response is returned without preference or model mutation

#### Scenario: Named off is distinct from a boolean toggle
- **GIVEN** an Ollama model advertises a toggle and named effort `"off"`
- **WHEN** the operator selects `/effort off` or `/effort toggle:off`
- **THEN** the former selects the exact named string and the latter selects boolean false
- **AND** typed commands and buttons use the same typed-choice validation

#### Scenario: Reserved prefixes cannot introduce aliases
- **GIVEN** advertised named values are `"high"`, `"toggle:off"` and `"level:high"`
- **WHEN** choices are rendered
- **THEN** their command forms are `high`, `level:toggle:off` and `level:level:high`
- **AND** `/effort level:high` is rejected rather than interpreted as named high
- **AND** default is reserved for omission and callback data contains only opaque tokens within 64 bytes, never advertised strings

#### Scenario: Default remains available without enrichment
- **GIVEN** the selected model has no matched controls or uses an adapter without effort encoding
- **WHEN** the operator requests `/effort`
- **THEN** default remains available to clear a saved override
- **AND** no unsupported choice is invented

#### Scenario: No model selection or first-use metadata gives guidance
- **GIVEN** no active model exists, or an active model has no public snapshot
- **WHEN** the operator requests `/effort`
- **THEN** the command gives the corresponding `/models` selection or refresh guidance
- **AND** an active model without a snapshot still offers default to clear saved effort; only the no-active-model case is guidance-only
- **AND** does not invoke inference, hidden refresh or change model selection

#### Scenario: Unauthenticated effort change is denied
- **GIVEN** a sender is not authorized by the existing Telegram policy
- **WHEN** they invoke `/effort` or its callback
- **THEN** access is denied and no model, preference or run is changed

### Requirement: Effort callbacks preserve ownership and freshness

Callbacks SHALL use opaque payloads at most 64 bytes, bound to user/chat, model and selection revision. Use SHALL recheck target and encodable choice. Expired/unknown, wrong-owner, changed-selection or removed choices SHALL mutate nothing and give safe reopen guidance. Success SHALL follow atomic persistence. Effort saves SHALL NOT increment selection revision; valid concurrent saves SHALL serialize last-successful-write-wins.

#### Scenario: Model changed after keyboard rendering
- **GIVEN** an effort keyboard was rendered for model-a and selection then moved to model-b
- **WHEN** the old effort button is used
- **THEN** neither model's effort changes
- **AND** the operator is asked to reopen `/effort`

#### Scenario: Catalog removed a rendered option
- **GIVEN** a valid button captured high and a successful refresh removed high
- **WHEN** that button is used
- **THEN** no preference is saved and reopen guidance is returned

#### Scenario: Wrong owner or expired token is refused
- **GIVEN** a button belongs to another user/chat or is expired or unknown
- **WHEN** the callback is used
- **THEN** no preference or model changes and no private selector data is exposed
