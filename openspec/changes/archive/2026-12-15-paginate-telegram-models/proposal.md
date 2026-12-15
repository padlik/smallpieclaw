## Why

The Telegram `/models` catalog reports how many entries it omitted but gives operators no way to browse or select them. Opening it also contacts every configured provider even when the cached catalog is recent.

## What Changes

- Make every catalog entry reachable through Previous and Next buttons on the existing Telegram message. Show the displayed range and total, and preserve the existing button-only model selection.
- Open the cached catalog on page one. Automatically refresh on open only when it is empty or more than 24 hours old; page navigation never refreshes providers.
- Make `/models refresh` and the existing Refresh button force a refresh and return to page one. Keep last-known candidates and report stale providers if refresh fails. Keep automatic retry throttling lightweight and let manual refresh bypass it.
- Do not add search, provider menus, a generic pagination framework, or a new command.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `telegram-command-surface`: `/models` supports in-place browsing, cache-aware opening, and explicit refresh.

## Impact

- Telegram catalog rendering, command and callback wiring, tests, and `/models` usage documentation.
- No new dependencies, configuration keys, or persistent files. No changes to the selection persistence contract or running work.
