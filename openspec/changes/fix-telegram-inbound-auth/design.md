## Context

The Telegram interface owns inbound sender checks. The registered text handler and all five upload registrations (document, photo, audio, video, and voice) reach `_on_message` and `_on_file` respectively. Both handlers assume `Update.effective_user` exists; `_send_unauthorized` also needs a sender ID for the existing denial behavior.

## Goals / Non-Goals

**Goals:** Return normally, without a Telegram reply, for an update with a message but no effective sender. Prove that known denied senders cannot start downloads or agent work and that authorized senders still can.

**Non-Goals:** Change who is authorized, change denial copy, expand scope to commands or callbacks, or change upload containment or shared-session admission.

## Decisions

1. **Guard at both handler entry points.** Once a message is present, check `effective_user` before dereferencing `.id`, creating the downloads directory, or dispatching work. Do not infer identity from the chat or route the missing-sender case through the known-user denial helper. A broader authorization refactor would touch unrelated command and callback paths.
2. **Preserve the two admitted flows.** For nonempty text, the sender ID passes the existing authorization check and text reaches `_run_agent_task`. For a captioned document, authorization precedes local directory creation, Telegram file lookup and download; the existing caption and artifact context reach `_run_agent_task` afterward. Known unauthorized users follow `_send_unauthorized` instead, with no download or dispatch. Session admission remains downstream.
3. **Test the boundary, not the membership predicate or live bot.** Use a normally constructed `TelegramInterface` with a fake bot transport and a spy at `_run_agent_task`. Exercise authorized, known unauthorized, and missing senders through both handlers in both `allowlist` and `pairing` modes. Use nonempty text and a captioned document; the document exercises the guard common to all file types and can expose a regression at both file and agent boundaries. Give each case an initially absent downloads directory under `tmp_path`; have the successful fake download create a small file there.

## Risks / Trade-offs

- A denial test could pass because its payload never reaches the relevant branch. Use matching authorized controls and assert lookup, download, and dispatch on the authorized upload.
- A task spy does not test Telegram routing or agent execution. Those are outside TEST-01; keeping the transport and agent offline makes this regression deterministic.

## Migration Plan

No migration or configuration changes. The test and source changes can be reverted together; reverting restores the prior missing-sender exception.

## Open Questions

None. No architectural boundary or prior decision changes.
