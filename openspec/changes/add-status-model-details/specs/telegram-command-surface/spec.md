## ADDED Requirements

### Requirement: Status shows active model details for new runs

When a model registry is wired and has an active selection that can be routed, `/status` SHALL show `Effort (new runs): <choice>` and then `Capabilities: <list> · Context: <size>` directly below the `LLM` line. The `LLM` line and both detail lines SHALL come from one coherent read of the same active selection.

#### Scenario: Uncached active selection still shows details
- **GIVEN** the active selection has no cached provider record but its connection is configured
- **WHEN** an authorized operator requests `/status`
- **THEN** both detail lines appear, using whatever public catalog metadata is cached for that model and `unknown` for anything missing

#### Scenario: Model line and details describe the same selection
- **GIVEN** the active selection changes while `/status` is being prepared
- **WHEN** an authorized operator requests `/status`
- **THEN** the `LLM` line, the effort line and the capabilities line all describe the same selection

### Requirement: Status shows effective effort for new runs

The effort line SHALL show the effective effort a new run would be pinned with: the saved override when it is still one of the model's current choices, otherwise `default`. It SHALL use the choice key `/effort` shows, and SHALL NOT show saved-versus-effective detail or the choice list.

#### Scenario: Saved effort override applies to new runs
- **GIVEN** the active model is `openai/gpt-5` and its saved effort `medium` is a current choice
- **WHEN** an authorized operator requests `/status`
- **THEN** the line below `LLM: openai/gpt-5` reads `Effort (new runs): medium`

#### Scenario: Effort without a usable override is default
- **GIVEN** the active model has no saved effort, or its saved effort is no longer one of its current choices
- **WHEN** an authorized operator requests `/status`
- **THEN** the effort line reads `Effort (new runs): default`
- **AND** no list of effort choices is shown

### Requirement: Status shows known-true capabilities

Capabilities SHALL list only known-true flags in the fixed order `reasoning`, `tools`, `image input` (reasoning, tool-calling and vision metadata), joined by `, `; the list is not exhaustive. With no true flag it SHALL be `none` when all three are explicitly false, otherwise `unknown`.

#### Scenario: All capabilities and context are known
- **GIVEN** the active model's metadata marks reasoning, tool calling and vision as true and its context window as 128000
- **WHEN** an authorized operator requests `/status`
- **THEN** the capabilities line reads `Capabilities: reasoning, tools, image input · Context: 128,000 tokens`

#### Scenario: Only known-true capabilities are listed
- **GIVEN** the active model's metadata marks tool calling true, reasoning false and vision unknown
- **WHEN** an authorized operator requests `/status`
- **THEN** the capabilities segment reads `Capabilities: tools`

#### Scenario: All capabilities explicitly absent
- **GIVEN** the active model's metadata marks reasoning, tool calling and vision as false
- **WHEN** an authorized operator requests `/status`
- **THEN** the capabilities segment reads `Capabilities: none`

#### Scenario: No capability known to be true with some unknown
- **GIVEN** the active model's metadata marks no capability true and at least one capability unknown
- **WHEN** an authorized operator requests `/status`
- **THEN** the capabilities segment reads `Capabilities: unknown`

### Requirement: Status shows exact cached context size

Context SHALL be the cached context-window size rendered as the exact comma-grouped count followed by ` tokens` when it is a positive integer. A missing, non-integer, boolean, zero or negative value SHALL render as `unknown`.

#### Scenario: Context size is exact
- **GIVEN** the active model's cached context window is 1048576
- **WHEN** an authorized operator requests `/status`
- **THEN** the context segment reads `Context: 1,048,576 tokens` with no rounding

#### Scenario: Context size unknown or invalid
- **GIVEN** the active model's cached context window is missing, zero, negative, boolean or not an integer
- **WHEN** an authorized operator requests `/status`
- **THEN** the context segment reads `Context: unknown`

### Requirement: Status model details are read-only

Showing model details SHALL NOT admit a model, resolve credentials, refresh any catalog, perform network I/O, write any preference or cache, or change the model or effort pinned to a running run.

#### Scenario: Status is read-only
- **GIVEN** a run is in progress with a pinned model and effort, and the active model's metadata is missing
- **WHEN** an authorized operator requests `/status`
- **THEN** no credential is resolved, no catalog refresh starts, and no preference or cache is written
- **AND** the running run's pinned model and effort are unchanged

### Requirement: Status keeps existing model labels without an active routable selection

When there is no model registry, no active selection, or an active selection that cannot be routed, `/status` SHALL show its existing `LLM` label unchanged and SHALL NOT add the effort or capabilities lines.

#### Scenario: Unchanged labels without details
- **GIVEN** the state in the table below
- **WHEN** an authorized operator requests `/status`
- **THEN** the `LLM` line shows the listed label
- **AND** no `Effort (new runs)` or `Capabilities` line appears

| State | `LLM` label |
|---|---|
| Registry wired, no selection | `no selection` |
| Registry wired, saved selection `openai/gpt-5` unavailable | `saved selection unavailable (openai/gpt-5)` |
| No registry, LLM client configured with name `main` and model `gpt-4o` | `main / gpt-4o` |
| No registry, no LLM client | `N/A` |

#### Scenario: Active selection that cannot be routed
- **GIVEN** the active selection names a connection that is no longer configured
- **WHEN** an authorized operator requests `/status`
- **THEN** `/status` still replies without an error
- **AND** no `Effort (new runs)` or `Capabilities` line appears
