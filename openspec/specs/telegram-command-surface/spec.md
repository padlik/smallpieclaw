# telegram-command-surface Specification

## Purpose
Define the supported user-visible Telegram slash command surface and the behavior for hidden and advanced commands. This specification governs which commands appear in Telegram command discovery, which are registered but hidden, and how help text reflects the public command surface.

## Requirements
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

### Requirement: Health slash command is removed
The system SHALL NOT provide `/health` as a Telegram slash command or hidden command handler.

#### Scenario: Health handler is not registered
- **WHEN** the Telegram interface registers command handlers
- **THEN** no handler MUST be registered for the `health` command

#### Scenario: Health diagnosis remains available without slash command
- **WHEN** a user wants a health diagnosis after `/health` removal
- **THEN** documentation MUST direct them to use a natural-language request or a scheduled job pattern instead of `/health`

### Requirement: Compress remains hidden and functional
The system SHALL keep manual context compression available as an advanced hidden Telegram command while excluding it from normal command discovery and help.

#### Scenario: Compress handler remains registered
- **WHEN** the Telegram interface registers command handlers
- **THEN** a handler MUST still be registered for the `compress` command

#### Scenario: Compress is documented as advanced behavior only
- **WHEN** documentation describes context compaction
- **THEN** automatic compaction MUST be presented as the normal context-window protection mechanism
- **AND** `/compress` MUST NOT appear in the primary public command table

### Requirement: Reset remains the visible context lifecycle command
The system SHALL keep `/reset` visible and documented as the user-facing command for saving or discarding task context and starting fresh.

#### Scenario: Reset remains discoverable
- **WHEN** the Telegram interface registers bot commands during startup
- **THEN** the registered command list MUST include `/reset`

#### Scenario: Reset remains in help and documentation
- **WHEN** an authorized user requests `/help`
- **THEN** the help text MUST include `/reset`
- **AND** documentation MUST continue to describe `/reset` and `/reset discard`

### Requirement: Agents command shows source-aware running agents
The `/agents` command SHALL display visible running sub-agent executions with distinct source/category labels.

#### Scenario: Agents list shows source labels
- **GIVEN** active visible agent records exist for multiple source categories
- **WHEN** an authorized operator runs `/agents`
- **THEN** the response includes each visible record
- **AND** each record shows whether it is `on-demand`, `scheduled`, `plan-step`, or `diagnostic`

#### Scenario: Managed cancellation help describes capacity scope
- **GIVEN** an authorized operator views `/agents` help or an empty `/agents` list
- **WHEN** the response mentions managed cancellation
- **THEN** it explains that managed cancellation applies to globally capacity-counted sources

#### Scenario: Explicit cancellation works for all visible sources
- **GIVEN** a visible running agent has any supported source category
- **WHEN** an authorized operator runs `/agents cancel <id-or-label>` for that record
- **THEN** cancellation is requested for the matching active record

### Requirement: Status command active-agent count uses visible registry records
The `/status` command SHALL report the total number of active visible sub-agent records in the global registry.

#### Scenario: Status count includes plan-step and diagnostic records
- **GIVEN** active registry records exist for `on-demand`, `scheduled`, `plan-step`, and `diagnostic` sources
- **WHEN** an authorized operator requests `/status`
- **THEN** the active-agent count includes all visible registered records
- **AND** the count is not limited to globally capacity-counted records

### Requirement: /stop cascades to all sub-agents

The `/stop` command SHALL cancel the main agent AND all on-demand and scheduled sub-agents by calling `cancel_all_managed()`. Plan-step and diagnostic sub-agents are already cancelled via the existing `PlanExecutor` bridge thread.

Feature: Telegram command surface
Rule: `/stop` means "stop everything" — the operator's "things are gone wrong" escape hatch.

#### Scenario: /stop cancels on-demand sub-agents
- **GIVEN** the main agent is running and sub-agents A (on-demand) and B (on-demand) are running in parallel
- **WHEN** the operator runs `/stop`
- **THEN** the main agent's cancel event is set
- **AND** A and B are cancelled via `cancel_all_managed()`
- **AND** the operator sees a confirmation that the main agent and all sub-agents are cancelling

#### Scenario: /stop cancels scheduled sub-agents
- **GIVEN** a scheduled sub-agent S is running
- **WHEN** the operator runs `/stop`
- **THEN** S is cancelled via `cancel_all_managed()`

#### Scenario: /stop cancels plan-step sub-agents via the existing bridge
- **GIVEN** the main agent is running an execution plan and plan-step sub-agents P1, P2 are running
- **WHEN** the operator runs `/stop`
- **THEN** the main agent's cancel event is set
- **AND** the PlanExecutor's bridge thread notices within 100ms and sets the plan's cancel event
- **AND** P1 and P2 are cancelled by the plan executor's own cancellation logic

### Requirement: /prompts command is registered and discoverable

The `/prompts` command SHALL be registered as a Telegram slash command and listed in help text. The command accepts three forms: bare `/prompts` (list recent), `/prompts search <query> [Nd/Nh] [--status=<S>] [--trace=<T>] [--since=<ISO>] [--until=<ISO>] [--page=<N>]` (text search with optional filters), and `/prompts show <id>` (display a single prompt's full record). The content contract for the list view is owned by the `prompt-tracking` capability; the search and show content contracts are also owned by `prompt-tracking`.

Feature: Telegram command surface
Rule: This requirement governs discovery and surface only; the list's fields, search behavior, and show display are specified in `prompt-tracking`.

#### Scenario: /prompts is registered as a command
- **WHEN** the Telegram interface registers bot commands during startup
- **THEN** the registered command list includes `/prompts`

#### Scenario: /prompts appears in help
- **WHEN** an authorized user requests `/help`
- **THEN** the help text includes `/prompts`

#### Scenario: /prompts help mentions search and show subcommands
- **WHEN** an authorized user requests `/help`
- **THEN** the help text mentions `/prompts search <query> [Nd/Nh]` for searching prompt history
- **AND** the help text mentions the filter flags `--status`, `--trace`, `--since`, `--until`, and `--page`
- **AND** the help text mentions `/prompts show <id>` for viewing a single prompt's details

### Requirement: /resume command is registered and discoverable

The `/resume` command SHALL be registered as a Telegram slash command and listed in help text. The command loads disk-persisted checkpoints and resumes interrupted runs. The checkpoint lifecycle, error card rendering, and resume behavior are owned by the `llm-error-recovery` capability; this requirement governs discovery and surface only.

Feature: Telegram command surface
Rule: `/resume` is the user-facing command for recovering interrupted runs from disk checkpoints.

#### Scenario: /resume is registered as a command
- **WHEN** the Telegram interface registers bot commands during startup
- **THEN** the registered command list includes `/resume`

#### Scenario: /resume appears in help
- **WHEN** an authorized user requests `/help`
- **THEN** the help text includes `/resume`
- **AND** the help text describes `/resume` as "Resume an interrupted run from a saved checkpoint"
- **AND** the help text mentions `/resume N` for selecting a specific checkpoint when multiple exist

### Requirement: Scheduled job history view is read-only and honest

The authenticated `/jobs history <tag>` view SHALL read retained **job execution records** directly and MUST NOT invoke the operator agent, create a prompt, or touch operator memory. It SHALL show retained run IDs, statuses, and timestamps, including removed once-jobs. Legacy records without execution IDs SHALL be identified as legacy/partial, with no fabricated IDs or completeness claim.

#### Scenario: History lists retained runs directly
- **GIVEN** an authenticated operator requests `/jobs history <tag>` for a tag with retained executions
- **WHEN** the command is handled
- **THEN** the response lists each retained execution ID, status, and timestamp
- **AND** no operator agent turn or memory access occurs

#### Scenario: Removed once-job remains visible in history
- **GIVEN** a once-job definition has been removed but its execution records remain retained
- **WHEN** the operator requests `/jobs history <tag>`
- **THEN** its retained run IDs, statuses, and timestamps are listed

#### Scenario: Legacy history is not fabricated as complete
- **GIVEN** a retained legacy record has no execution ID and contains truncated output
- **WHEN** it appears in `/jobs history <tag>`
- **THEN** it is identified as legacy/partial with its mapped status and timestamp
- **AND** no execution ID or missing output is fabricated

### Requirement: Scheduled job result view is read-only and complete

The authenticated `/jobs result <execution-id>` command SHALL present one complete retained outcome directly from its **job execution record**, without invoking the operator agent, creating an operator prompt, or reading or modifying operator memory. A result exceeding Telegram's message limit SHALL be delivered as a complete UTF-8 text document. Unknown or expired execution IDs SHALL report that the result is unavailable.

#### Scenario: Result command returns complete retained outcome
- **GIVEN** an authenticated operator requests `/jobs result <execution-id>` for a retained record
- **WHEN** the complete result fits within Telegram's message limit
- **THEN** the command returns the full result without truncation
- **AND** it does not invoke the operator agent or alter context

#### Scenario: Large result is delivered as a document
- **GIVEN** an authenticated operator requests a retained result larger than Telegram's message limit
- **WHEN** the command presents the result
- **THEN** it delivers the complete result as a UTF-8 text document
- **AND** it does not truncate the result or invoke the operator agent

#### Scenario: Unknown or expired result is unavailable
- **GIVEN** an authenticated operator requests `/jobs result <execution-id>` for an unknown or expired ID
- **WHEN** the command performs the lookup
- **THEN** it reports that the result is unavailable
- **AND** it does not access operator memory or create a prompt

### Requirement: Scheduled job history distinguishes unknown, empty, and removed tags

For `/jobs history <tag>`, a tag with no active definition and no retained runs SHALL be reported unknown; an active job with no retained runs SHALL be reported as empty history; a removed once-job with retained records SHALL remain known until those records expire.

#### Scenario: Unknown tag history is reported
- **GIVEN** an authenticated operator requests history for a tag with no active definition and no retained runs
- **WHEN** the command looks up the tag
- **THEN** the command reports the tag as unknown

#### Scenario: Empty history is reported for an active job
- **GIVEN** an authenticated operator requests history for a tag with an active definition but no retained runs
- **WHEN** the command looks up the tag
- **THEN** the command reports empty history

### Requirement: Job history and result commands are authenticated and discoverable

`/jobs history` and `/jobs result` SHALL be available only to the authenticated operator and SHALL be documented as read-only views in `/help` and `/jobs` usage. A missing required argument SHALL return usage text without invoking the operator agent. Existing `/jobs`, `/agents`, and `/stop` contracts MUST remain unchanged.

#### Scenario: Missing arguments show command usage
- **GIVEN** an authenticated operator invokes `/jobs history` or `/jobs result` without its required argument
- **WHEN** the command is handled
- **THEN** it returns the corresponding usage text without invoking the operator agent

#### Scenario: Existing management commands remain available
- **GIVEN** an authenticated operator uses existing `/jobs`, `/agents`, or `/stop` commands
- **WHEN** the new history/result subcommands are added
- **THEN** the existing command and cancellation contracts remain unchanged

#### Scenario: Help discovers the history and result views
- **GIVEN** an authenticated operator requests `/help` or views `/jobs` usage
- **WHEN** command help is presented
- **THEN** it documents `/jobs history <tag>` and `/jobs result <execution-id>` as read-only views
- **AND** it preserves the existing `/jobs` management command guidance

#### Scenario: Unauthenticated user cannot read job records
- **GIVEN** a Telegram user is not authenticated as the authorised operator
- **WHEN** that user requests `/jobs history <tag>` or `/jobs result <execution-id>`
- **THEN** access is denied under the existing authentication policy
- **AND** no retained job information is disclosed

### Requirement: `/models` lists, refreshes, and selects discovered models

Authorized `/models` SHALL page through all cached candidates in place and select only by candidate button. With providers configured, plain `/models` SHALL refresh all automatically only outside the 60-second cooldown and exactly when the cache is empty or any configured provider lacks a usable last success or last succeeded over 24 hours ago. Only the exact `refresh` argument or Refresh button SHALL force refresh. Refresh SHALL update only the cache.

#### Scenario: The registry is mandatory
- **GIVEN** the model registry is absent
- **WHEN** startup is attempted
- **THEN** startup SHALL fail without a registry-absent listing or mutation path

#### Scenario: Every nonempty page identifies its range and offers opaque selection buttons
- **GIVEN** a catalog with one or more candidates
- **WHEN** any nonempty page is rendered, including the only page of a single-page catalog
- **THEN** it SHALL show `Showing X–Y of N` and label capabilities and limits as advisory, not budgets or a callability promise
- **AND** every Select button SHALL carry only an opaque callback token of at most 64 bytes, even for short model IDs

#### Scenario: `/models` presents a concise catalog
- **GIVEN** the cache holds more candidates than fit on one page, with fresh and stale providers
- **WHEN** an authorized user invokes `/models`
- **THEN** the message shows only the first page's complete candidate entries, provider freshness, and the active selection marked saved or automatic
- **AND** the message shows the displayed range and total as `Showing X–Y of N`
- **AND** navigation controls offer only available directions, so the first page carries no `← Previous`
- **AND** each page shows the saved or unsaved automatic active choice even when uncached, and shows per-provider fresh/stale status for the provider rows that fit; if any provider rows are omitted to fit the message budget, the page reports how many were omitted
- **AND** capabilities and limits SHALL be labelled advisory, not budgets or a callability promise
- **AND** no general pagination framework is introduced

#### Scenario: Navigation in either direction leaves providers and selection untouched
- **GIVEN** an open catalog message
- **WHEN** the operator taps either `← Previous` or `Next →`
- **THEN** neither direction SHALL contact providers or fetch public metadata
- **AND** neither direction SHALL change the active selection or write the selection preference

#### Scenario: `Next →` edits the open message in place
- **GIVEN** an authorized user's `/models` message shows page one of a multi-page catalog
- **WHEN** the user taps `Next →`
- **THEN** that message is edited in place to show the following page with its own `Showing X–Y of N`
- **AND** the keyboard offers only available `← Previous` and `Next →` controls, the Refresh control, and Select buttons for the newly visible entries
- **AND** no provider is contacted and neither the active selection nor the preference changes
- **AND** navigation in either direction SHALL use opaque callbacks of at most 64 bytes with bounded, expiring in-memory state scoped to the user, chat and message

#### Scenario: Variable-size pages still reach every candidate
- **GIVEN** a catalog snapshot whose entry metadata and provider details make pages hold different entry counts under the 20-entry cap
- **WHEN** the operator walks `Next →` to the last page and returns with `← Previous`
- **THEN** every candidate in the snapshot appears on exactly one page, complete and unskipped
- **AND** every page SHALL fit 1–20 complete entries within Telegram's message budget and advance by the number actually rendered
- **AND** `← Previous` restores the exact earlier page boundaries recorded for the same snapshot, never subtracting a fixed page size

#### Scenario: Open message keeps a stable snapshot
- **GIVEN** an authorized user's `/models` message is open and the cached catalog is refreshed by another path
- **WHEN** the user navigates with `Next →` or `← Previous`
- **THEN** the pages shown still come from the snapshot captured when the message was opened or last explicitly refreshed
- **AND** Select buttons continue to resolve against that snapshot's captured selectors under unchanged token rules
- **AND** the displayed range and total reflect the snapshot until the operator explicitly refreshes or reopens `/models`

#### Scenario: Expired navigation state asks to reopen
- **GIVEN** a navigation callback whose browse state has expired or is unknown
- **WHEN** the callback is used
- **THEN** no catalog message is edited
- **AND** the operator is asked to reopen `/models`
- **AND** the active selection and preference are unchanged

#### Scenario: Foreign navigation taps do not edit or select
- **GIVEN** a navigation callback arriving from a different user, chat, or message than its browse state is scoped to
- **WHEN** the callback is handled
- **THEN** no catalog message is edited and no selection is made
- **AND** the owner's open catalog message and browse state are unaffected

#### Scenario: Uncached active selection is shown
- **GIVEN** the saved selection is not among the cached candidates
- **WHEN** an authorized user invokes `/models`
- **THEN** the selection is shown as active and saved without being marked unavailable

#### Scenario: Empty cache leaves commands usable
- **GIVEN** the cache has no candidates and every provider failed
- **WHEN** an authorized user invokes `/models`
- **THEN** the response states that no candidates are cached and offers refresh only; it names no typed selection command
- **AND** unrelated commands remain available

#### Scenario: Empty cache with no configured providers skips automatic discovery
- **GIVEN** the cached view has no candidates and no provider is configured
- **WHEN** an authorized user invokes plain `/models`
- **THEN** no automatic discovery attempt is made and the existing empty-cache guidance is presented

#### Scenario: Typed select text is not a selection route
- **GIVEN** a saved active selection with known preference bytes, or an automatic active selection with no preference file
- **WHEN** the authorized operator sends `/models select openai-prod/gpt-new`
- **THEN** the catalog is shown as for `/models` and no selection is made
- **AND** neither the preference (bytes or absence) nor the active selection change

#### Scenario: Corrupt preference with an empty cache recovers after a successful refresh
- **GIVEN** `model-selection.toml` is corrupt, the cache has no candidates, and no automatic selection was made
- **WHEN** the operator refreshes and a provider returns candidates, then selects one with its button
- **THEN** the corrupt preference is atomically replaced before the selection is published and active without a restart
- **AND** until then `/models` reports the corrupt preference without file content, offers refresh only, and refresh updates only the cache and never writes or repairs the preference

#### Scenario: Refresh failure preserves stale inventory
- **GIVEN** a provider refresh fails
- **WHEN** `/models` displays the catalog
- **THEN** its last-good candidates remain selectable and marked stale
- **AND** the failure does not disable unrelated commands or change the active selection

#### Scenario: Fresh providers open without discovery
- **GIVEN** a nonempty cached view where no configured provider is more than 24 hours past its last successful discovery, and one provider is exactly 24 hours past it
- **WHEN** an authorized user invokes plain `/models`
- **THEN** the cached catalog opens on page one without contacting any provider

#### Scenario: Empty inventory triggers discovery even with recent successes
- **GIVEN** two configured providers recently succeeded but returned no candidates and no automatic attempt has started in this process
- **WHEN** an authorized user invokes plain `/models`
- **THEN** both providers are refreshed once before page one or empty-cache guidance is presented

#### Scenario: Aged or never-successful provider triggers one automatic attempt outside cooldown
- **GIVEN** a nonempty cached view and no automatic refresh cooldown in effect
- **AND** one configured provider last succeeded more than 24 hours ago or has no usable last-success timestamp, while all others succeeded recently
- **WHEN** an authorized user invokes plain `/models`
- **THEN** one automatic refresh attempt covering every configured provider runs before the catalog is presented
- **AND** age SHALL be judged per provider from UTC last-success timestamps, never cache revision or file age
- **AND** a provider whose latest attempt failed keeps its earlier last-success timestamp, so a recent failure neither freshens it nor erases its history

#### Scenario: Repeated automatic attempts are throttled
- **GIVEN** an automatic refresh attempt started less than 60 seconds ago and failed, partially failed, or produced no candidates
- **WHEN** an authorized user invokes plain `/models` again
- **THEN** no new automatic attempt is made and the cached catalog is presented on page one
- **AND** the process-wide cooldown SHALL run for 60 seconds of monotonic time from each automatic attempt's start regardless of outcome

#### Scenario: Automatic discovery becomes eligible at exactly 60 seconds
- **GIVEN** a configured provider still has no usable last-success timestamp after a failed automatic attempt
- **WHEN** an authorized user opens `/models` exactly 60 seconds after that last automatic attempt started
- **THEN** one new automatic refresh of all configured providers runs before the catalog is presented

#### Scenario: Manual refresh bypasses the cooldown
- **GIVEN** an automatic refresh attempt ran less than 60 seconds ago
- **WHEN** the operator invokes `/models refresh` or taps the Refresh control on an open catalog message
- **THEN** a forced refresh covering every configured provider runs immediately
- **AND** page one of the resulting catalog is presented, replacing that message's browse state

#### Scenario: Only the exact refresh argument forces a refresh
- **GIVEN** a nonempty cached view where every configured provider is fresh
- **WHEN** the operator sends `/models refresh`
- **THEN** every configured provider is refreshed and page one of the result is presented
- **AND** any other argument, such as `/models refresh now` or `/models refresh-all`, behaves exactly like plain `/models`, forcing no discovery and selecting nothing

#### Scenario: Failed forced refresh keeps the last-known catalog
- **GIVEN** a cached view with candidates and a forced refresh whose providers fail
- **WHEN** the operator invokes `/models refresh`
- **THEN** page one presents the last-known candidates, marked stale with the failed providers reported
- **AND** the active selection and preference are unchanged

#### Scenario: Callback payload does not include model identity
- **GIVEN** a canonical model ID is longer than Telegram's callback limit
- **WHEN** the selection button is rendered
- **THEN** it carries only an opaque token of at most 64 bytes
- **AND** the token resolves to the selector server-side

#### Scenario: Expired or removed selection token is rejected
- **GIVEN** a selection callback token expired or is unknown
- **WHEN** the callback is used
- **THEN** active selection and preference are unchanged
- **AND** the operator is asked to reopen `/models`
- **AND** an unexpired token whose candidate was later removed from the cache is not rejected for that reason

#### Scenario: Stale legacy model-name callback is refused
- **GIVEN** an authenticated user sends a callback whose payload is the raw legacy form `model:<name>` rather than an opaque token
- **WHEN** the callback is handled
- **THEN** it is refused and the operator is asked to reopen `/models`
- **AND** the active selection and preference bytes are unchanged and nothing is mutated
- **AND** opaque-token validation and expiry rules are unchanged

#### Scenario: Selection persistence fails
- **GIVEN** a candidate button is chosen but the preference cannot be persisted
- **WHEN** selection is attempted
- **THEN** the old active selection remains
- **AND** prior preference bytes remain unchanged and no success is reported

#### Scenario: Selecting replaces a corrupt preference
- **GIVEN** `/models` reports the saved preference as corrupt
- **WHEN** the operator selects a candidate
- **THEN** the preference is atomically replaced and the selection is active without restart

#### Scenario: Button selection needs no main selection and no cache membership
- **GIVEN** a valid unexpired token captures a selector
- **WHEN** its candidate button is used, whether or not a main selection is active
- **THEN** selection SHALL validate only the captured selector's non-empty first-slash shape and configured connection, never cache membership or upstream existence

#### Scenario: Button selection persists before it is published or reported
- **GIVEN** a candidate button is chosen
- **WHEN** the selection succeeds
- **THEN** the preference SHALL be atomically persisted before the active selection is published or success is reported

#### Scenario: Corrupt preference is reported without content or automatic fallback
- **GIVEN** the saved preference is corrupt or invalid
- **WHEN** `/models` displays the catalog
- **THEN** it SHALL say so without showing file content and SHALL NOT fall back to an automatic selection
- **AND** a deliberate button selection SHALL replace the preference without a restart

#### Scenario: Saved selection stays active while the cache is empty
- **GIVEN** a valid saved selector and an empty cache
- **WHEN** `/models` displays the catalog
- **THEN** the saved selector remains active and displayed
- **AND** with no usable unexpired candidate token, new selection buttons wait until a refresh or provider recovery produces candidates
- **AND** an already-issued usable unexpired token can still select its captured selector even if a refresh left the cache empty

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

### Requirement: Authorized aliases share one interactive session

Telegram SHALL admit at most one **operator turn**, `/reset`, or `/compress` operation at a time across all authorized aliases for the bot. Admission SHALL cover setup, execution and cleanup, including work still running after cancellation of the waiting update. Busy `/reset` and `/compress` SHALL be refused without changing context. `/stop` and tool-confirmation callbacks SHALL NOT wait for session admission. **Scheduled runs** SHALL remain outside this gate.

#### Scenario: Context commands are busy across aliases
- **GIVEN** one authorized alias is executing an operator request, resetting context, or compressing context
- **WHEN** another authorized alias invokes `/reset` or `/compress`
- **THEN** Telegram says "⚠️ Agent is busy. Wait for the current operation to finish."
- **AND** the second command neither changes context nor queues work

#### Scenario: Cancellation does not admit a second worker early
- **GIVEN** a Telegram update is cancelled while its admitted work is still running
- **WHEN** another alias requests a session operation before that work and cleanup finish
- **THEN** the new operation receives its usual busy or deferral outcome and is not dispatched
- **AND** a later request can be admitted after the original operation releases the session

#### Scenario: Stop and confirmation remain available during active work
- **GIVEN** an admitted operation holds the session
- **WHEN** the operator sends `/stop` or responds to a valid tool-confirmation request
- **THEN** the respective authorized control is handled without waiting for the session to become free

### Requirement: Ordinary deferred prompts remain sender-owned

Ordinary prompts arriving while the session is busy SHALL defer without automatic execution. Telegram SHALL retain only the latest unredeemed deferred prompt per sender. After releasing the session, Telegram SHALL attempt to offer Run/Discard for pending prompts via their original messages. Controls SHALL remain single-use and redeemable only by the originating authorized sender. A newer deferral SHALL invalidate older controls for that sender, even if they arrive late.

#### Scenario: Deferred offers go to each original sender
- **GIVEN** ordinary prompts from two authorized aliases were deferred during the same busy period
- **WHEN** the session becomes free
- **THEN** Telegram attempts to offer Run/Discard on each sender's latest original message
- **AND** neither prompt runs automatically and neither sender can redeem the other's controls

#### Scenario: A late control cannot run a replaced message
- **GIVEN** a sender has deferred a newer prompt since a previous Run offer was prepared
- **WHEN** the sender presses Run on the old offer
- **THEN** Telegram treats it as expired and runs neither prompt
- **AND** the newer prompt's controls remain usable by the sender

#### Scenario: Deferred Run follows ordinary admission
- **GIVEN** a sender has a valid Run control and the session is busy again
- **WHEN** the sender presses Run
- **THEN** the prompt is deferred again under the ordinary rules rather than executed
- **AND** the consumed control cannot be used again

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
