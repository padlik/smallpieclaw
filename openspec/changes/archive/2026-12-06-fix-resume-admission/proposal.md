## Why

Telegram checks whether `/resume` can run before awaiting its announcement, then passes the selected checkpoint through mutable per-sender state. Overlapping requests can lose that association or turn the saved goal into a fresh prompt, and authorized aliases currently have separate locks on one shared controller.

## What Changes

- Keep the selected checkpoint with its resume request. Announce “Resuming” only after Telegram reserves the shared session, and refuse a busy resume without queuing it.
- If a Telegram reply fails before dispatch, release the reservation without changing the checkpoint or passing it to a later request. If controller admission refuses the selected checkpoint, show the existing recovery failure or model-selection guidance rather than running the saved goal as a new prompt.
- Serialize interactive work and `/reset` and `/compress` across authorized aliases, while keeping ordinary deferred messages and Run/Discard controls with their original senders. `/stop` and confirmation callbacks remain responsive.
- Preserve checkpoint selection, eligibility, model admission and retirement, authorization, and **scheduled runs**. No new configuration, commands, or separate alias sessions.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `llm-error-recovery`: Extend busy rejection across authorized aliases; specify when Telegram announces resume and what happens on pre-dispatch reply failure or controller refusal.
- `telegram-command-surface`: Define shared session admission for each **operator turn**, `/reset`, and `/compress`, with existing busy replies, sender-owned ordinary deferral, and `/stop` and confirmation callbacks outside the gate.

## Impact

- Telegram command, runner, and deferred-offer paths; focused concurrency and reply-failure regressions.
- No change to public command syntax, checkpoint format, provider transport, dependencies, or scheduler behavior.
