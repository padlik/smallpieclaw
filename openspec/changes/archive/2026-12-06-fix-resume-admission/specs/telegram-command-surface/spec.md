## ADDED Requirements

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
