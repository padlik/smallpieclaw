## Why

The TEST-01 audit found no direct denial coverage in the real Telegram text and upload handlers. Both handlers check known sender IDs, but both can raise before rejecting an update that lacks an effective sender; this is not evidence that unauthorized work can run today.

## What Changes

- Drop senderless text and file updates silently, before downloads, local writes, or agent dispatch, without raising an exception.
- Verify that known unauthorized senders still get the existing denial response with no upload or agent work, and that authorized text and captioned documents still reach their intended destinations. Cover allowlist and pairing modes.
- Leave pairing policy, group-chat support, upload containment, command/callback behavior, and session admission unchanged.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

None. This corrects exception handling and adds regression coverage without changing who may use the bot or what authorized senders may do.

## Impact

- Production: `_on_message` and `_on_file` in `telegram_interface.py`.
- Tests: offline, real-handler coverage in `tests/test_telegram_inbound_auth.py`.
- No new dependency, configuration, migration, or external test service.
