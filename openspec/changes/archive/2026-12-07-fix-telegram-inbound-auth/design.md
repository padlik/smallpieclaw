## Context

The Telegram interface owns inbound sender checks. The registered text handler and all five upload registrations (document, photo, audio, video, and voice) reach `_on_message` and `_on_file` respectively. Both handlers assume `Update.effective_user` exists; `_send_unauthorized` also needs a sender ID for the existing denial behavior.

Commands reach `telegram_commands.py`. Every command except `/pair` and `/myid` is wrapped in `_require_auth`, which treats a missing sender as unauthorized and passes the update to `_send_unauthorized`, where `effective_user.id` raises. `cmd_pair` and `cmd_myid` dereference the sender ID directly. Callback handlers go through `_require_cb_auth`, which already rejects a missing caller.

## Goals / Non-Goals

**Goals:** Return normally, without a Telegram reply, for a text, file, or command update with a message but no effective sender. Prove that known denied senders cannot start downloads, agent work, or command bodies and that authorized senders still can.

**Non-Goals:** Change who is authorized, change denial copy, change callback handling, or change upload containment or shared-session admission.

## Decisions

1. **Guard at both handler entry points.** Once a message is present, check `effective_user` before dereferencing `.id`, creating the downloads directory, or dispatching work. Do not infer identity from the chat or route the missing-sender case through the known-user denial helper. A broader authorization refactor would touch unrelated command and callback paths.
2. **Preserve the two admitted flows.** For nonempty text, the sender ID passes the existing authorization check and text reaches `_run_agent_task`. For a captioned document, authorization precedes local directory creation, Telegram file lookup and download; the existing caption and artifact context reach `_run_agent_task` afterward. Known unauthorized users follow `_send_unauthorized` instead, with no download or dispatch. Session admission remains downstream.
3. **Test the boundary, not the membership predicate or live bot.** Use a normally constructed `TelegramInterface` with a fake bot transport and a spy at `_run_agent_task`. Exercise authorized, known unauthorized, and missing senders through both handlers in both `allowlist` and `pairing` modes. Use nonempty text and a captioned document; the document exercises the guard common to all file types and can expose a regression at both file and agent boundaries. Give each case an initially absent downloads directory under `tmp_path`; have the successful fake download create a small file there.
4. **Guard the command entry points the same way.** The primary guards are at entry: `_require_auth` returns silently when `effective_user` is `None`, before calling `_send_unauthorized` or the wrapped command, and splits that case from the known-but-unauthorized branch, which keeps its existing denial. `cmd_pair` returns silently at its top, before the pairing-mode check, so a senderless update gets no reply and never issues, consumes, or redeems a token. `cmd_myid` returns silently before reading the ID. No per-command guards are added to decorated commands.
5. **Backstop in the denial helper.** `_send_unauthorized` returns without a reply when `effective_user` is `None`, so a future caller cannot turn a missing sender into an exception. It is a backstop, not the primary guard: tests prove each entry-point guard independently by asserting the helper is not reached (decorator, through a spy that wraps the real helper) or that no reply or state change occurs (`/pair`, `/myid`), and test the helper's no-op directly.
6. **Test commands through the real code.** Use the same real `TelegramInterface` in both modes with the real `_require_auth`, `_is_authorized`, and `_send_unauthorized`. Use `cmd_unpair` as the representative decorated command, in both modes, with a separately seeded target ID (also authorized and holding a pending token) rather than the caller's own: missing leaves `allowed_ids` and `_pending_pairs` unchanged with no reply and the wrapped `_send_unauthorized` spy not called; denied gets the existing mode-specific denial and leaves both unchanged; authorized removes the target from `allowed_ids` and its token from `_pending_pairs`. For `cmd_pair` in pairing mode: a senderless update with a valid pending token neither consumes it nor changes `allowed_ids`, and gets no reply; a senderless update without arguments issues no token and gets no reply; an authorized sender without arguments still receives a token; a known sender redeeming a valid token is still added to `allowed_ids` (positive control for the argument branch); a known unauthorized sender without arguments still gets the pairing-mode denial and no token is issued. For `cmd_pair` in allowlist mode: a senderless update gets no reply (proving the guard sits before the pairing-mode check); a present sender still gets "Pairing mode is not enabled." For `cmd_myid` in both modes: missing gets no reply and authorized gets its ID. Call `_send_unauthorized` directly in both modes: a senderless update returns without a reply or exception; a known sender still gets the mode-specific denial.

## Risks / Trade-offs

- A denial test could pass because its payload never reaches the relevant branch. Use matching authorized controls and assert lookup, download, and dispatch on the authorized upload, and the command body's effect for authorized commands.
- A task spy does not test Telegram routing or agent execution. Those are outside TEST-01; keeping the transport and agent offline makes this regression deterministic.
- The helper backstop could mask a missing entry-point guard. Decision 5's test split keeps each guard independently observable.

## Migration Plan

No migration or configuration changes. The test and source changes can be reverted together; reverting restores the prior missing-sender exception.

## Open Questions

None. No architectural boundary or prior decision changes.
