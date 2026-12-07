## Why

The TEST-01 audit found no direct denial coverage in the real Telegram text and upload handlers. Both handlers check known sender IDs, but both can raise before rejecting an update that lacks an effective sender; this is not evidence that unauthorized work can run today.

The review panel for the first implementation found the same missing-sender exception on the command path: the shared command authorization decorator hands a senderless update to the denial helper, which dereferences the sender ID, and the undecorated `/pair` and `/myid` commands dereference it directly. Callback handlers already reject a missing caller.

## What Changes

- Drop senderless text and file updates silently, before downloads, local writes, or agent dispatch, without raising an exception.
- Drop senderless command updates silently, without raising an exception: in the shared command authorization decorator before the denial helper or the command body runs, and in the undecorated `/pair` and `/myid` commands before any sender ID is read, any reply is sent, or any pairing state changes.
- Make the denial helper a silent no-op when the update has no sender, so no caller can turn a missing sender into an exception.
- Verify that known unauthorized senders still get the existing denial response with no upload or agent work, and that authorized text and captioned documents still reach their intended destinations. Cover allowlist and pairing modes.
- Verify that senderless decorated-command, `/pair`, and `/myid` updates are dropped silently with no reply, no command body, and no pairing-state change; that a known unauthorized sender is still denied by a decorated command; and that authorized `/myid`, `/pair` token issuance, and decorated-command behavior are unchanged.
- Leave pairing policy, group-chat support, upload containment, callback behavior, and session admission unchanged.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

None. This corrects exception handling and adds regression coverage without changing who may use the bot or what authorized senders may do.

## Impact

- Production: `_on_message`, `_on_file`, and `_send_unauthorized` in `telegram_interface.py`; `_require_auth`, `cmd_pair`, and `cmd_myid` in `telegram_commands.py`.
- Tests: offline, real-handler coverage in `tests/test_telegram_inbound_auth.py`.
- No new dependency, configuration, migration, or external test service.
