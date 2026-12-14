## Context

The registry already exposes an immutable, sorted `CatalogView` with per-provider last-success timestamps. The formatter caps and fits the first slice; commands then mint buttons for its rendered IDs. Navigation and refresh belong in the Telegram layer. ADR-0040's cache/selection split and ADR-0045's button-only selection remain unchanged.

## Goals / Non-Goals

Reach every candidate in one editable chat message and avoid unnecessary discovery calls. No visual redesign, framework, new persistence, or changes to model admission, provider discovery, and preference handling.

## Decisions

- **Stable pages.** Capture one sanitized catalog view and notices when opening or explicitly refreshing. The formatter produces contiguous pages, each with at most 20 complete entries and within Telegram's text budget, reserving room for at least one compact model before fitting optional provider details. Advance by the number rendered, not 20. Render `Showing X–Y of N` for nonempty results; keep existing empty guidance. Create Select tokens from the same snapshot's visible entries, not a second registry view.
- **Navigation.** Keep bounded, expiring in-memory browse state scoped to user, chat, and catalog message. Use short opaque navigation callbacks, at most 64 bytes. Ack and edit that message with only available `← Previous` and `Next →` controls, plus Refresh and existing Select buttons. Expired state asks the owner to reopen `/models`; foreign taps do not edit the message or change selection. Never refresh or persist a preference on navigation. A successful message refresh replaces its browse state; Select token lifetime and redemption do not change.
- **Refresh policy.** Plain `/models` reads the cached view first. With configured providers, refresh if the view is empty or any provider has no usable last-success timestamp or is more than 24 hours past its last success (exactly 24 hours does not qualify). Use UTC timestamps rather than catalog revision or file mtime. A recent failure does not count as a success or erase a prior timestamp. An empty view with no configured providers does not need automatic discovery.
- **Manual refresh and retry.** An exact `/models refresh` argument and the existing Refresh button both force the existing refresh path and present page one. Other arguments act like plain `/models` and never select. Keep one process-local monotonic 60-second automatic-attempt gate in the Telegram interface, reserved before the first await: it dampens repeated failures, partial failures, and successful but empty results with no extra error-state tracking. Manual refresh bypasses the gate. Preserve existing stale inventories and sanitized refresh notices.

## Risks / Trade-offs

- Large metadata or many providers can shrink a page → fit complete entries with forward progress; never skip candidates.
- A catalog can change while a message is open → stable snapshot until explicit refresh, expiry, or reopening; selection continues to honor existing token rules.
- A provider that stays down can trigger periodic retries on later opens → short automatic-attempt gate; manual refresh remains immediate.

## Migration Plan

None. Restart discards browse state and the retry gate; cached inventory and saved selection are unchanged.

## Open Questions

None.
