## MODIFIED Requirements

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
