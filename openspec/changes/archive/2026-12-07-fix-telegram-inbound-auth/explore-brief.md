## TEST-01 exploration brief

Exercise the real Telegram text and file handlers offline. A check of `_is_authorized` alone misses a handler that bypasses it; live polling adds external dependencies without improving evidence for this handler boundary.

| Sender (in allowlist and pairing modes) | Nonempty text | Captioned document |
|---|---|---|
| Authorized | Dispatch text once | Look up and download once, then dispatch caption and artifact once |
| Known but not authorized | Existing denial reply; no dispatch | Existing denial reply; no lookup, download, local write, or dispatch |
| Missing | Return silently without raising or dispatching | Return silently without raising, looking up, downloading, writing, or dispatching |

`_on_message` and `_on_file` read `Update.effective_user`; a present sender's ID continues through `_is_authorized`, and denied known senders continue through `_send_unauthorized`. For an admitted document, `_on_file` calls `ctx.bot.get_file`, downloads under the configured downloads directory, and passes the caption and artifact context to `_run_agent_task`. Fix only the absent-sender exception at the two entry points. Keep permission policy, session admission, upload containment, group-chat pairing, commands, and callbacks unchanged.

No unresolved product decision. No live Telegram, provider, or VM required to verify.

## Addendum — command path (reopened 2026-12-07)

The review panel found the same missing-sender exception on the command path; the user chose to fold it into this change. Callbacks (`_require_cb_auth`) already reject a missing caller and stay unchanged.

| Entry point | Missing sender (allowlist and pairing) | Known but not authorized | Authorized |
|---|---|---|---|
| `_require_auth` (all decorated commands) | Return silently; no denial helper, no command body | Existing denial reply; no command body | Command body runs unchanged |
| `cmd_pair` (undecorated) | Return silently before the pairing-mode check; no reply, no token issued or consumed, `allowed_ids` unchanged | Unchanged | Unchanged (token issuance / redemption) |
| `cmd_myid` (undecorated) | Return silently; no reply | n/a (no authorization check) | Unchanged (replies with the ID) |
| `_send_unauthorized` (backstop) | Return silently; no reply | Existing mode-specific denial reply | n/a |

Rejected alternatives: replying with denial copy to a senderless command (no ID to report, and it diverges from the text/file decision); inferring identity from the chat (same reason as Decision 1); a separate change (user chose to fold in).
