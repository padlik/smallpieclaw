## 1. Bind resume intent to the admitted request

- [ ] 1.1 In `tests/test_resume_command.py` and `tests/test_resume_eligibility.py`, drive the real Telegram runner with a recording handler and bounded event barriers. Pause the first resume at its announcement; cover same-account `/resume N` overlap, ordinary deferral during setup, and an already-busy resume leaving an existing deferred item untouched. Cover failure at each pre-dispatch reply: no dispatch, unchanged checkpoint, released gate, and a subsequent ordinary run with `resume_from=None`. Record focused red evidence.
- [ ] 1.2 In `telegram_commands.py` and `telegram_interface.py`, pass the selected trace and escaped announcement directly into the task path, remove `_pending_resume`, and reserve admission before awaited setup. Busy resume returns the existing message, never defers, and never dispatches. Update affected private fixtures. Verify the selected trace reaches the handler exactly once; preserve selection/listing and verify missing-checkpoint refusal is surfaced without provider send or fresh execution, using `tests/test_agent_controller_resume.py` and `tests/test_active_model_resume_transport.py` alongside the Telegram tests.

Evidence: At the Telegram boundary, assert the existing fixed refusal is displayed for a vanished checkpoint, not a generic exception. Assert that the prompt registry uses the new request trace while the selected historical trace is carried separately to recovery.

## 2. Share session admission without sharing deferred controls

- [ ] 2.1 In `tests/test_deferred_message.py` and `tests/test_telegram_session_commands.py`, cover cross-alias `/resume`, text, `/reset` and `/compress` while busy; per-sender offers after run or session-command completion or failure; single-use redemption and owner denial; and Run being deferred again if busy. Include an offer held in flight while a new turn defers another message: its old token expires and old cleanup cannot consume the new pending offer. Record focused red evidence.
- [ ] 2.2 Use one Telegram session gate for agent dispatch (including captioned media and deferred Run), `/reset`, and `/compress`. Separate latest unredeemed token tracking from offers waiting to be sent; detach offers with no await before releasing, deliver them outside the gate via their original messages, and invalidate replaced payloads even when an offer is in flight. Update `telegram_callbacks.py` and private fixtures where needed; confirm focused green and `/stop` and confirmation callbacks remaining outside admission.

Evidence: Verify scheduler dispatch neither takes nor waits on the interactive gate; distinguish dispatch from the existing deferral of scheduled Telegram notices.

## 3. Preserve session ownership through cancellation

- [ ] 3.1 Add event-barrier regressions for cancellation before dispatch and after worker dispatch, including cancellation repeated while turn cleanup waits. Assert no second worker enters early, the result/typing/prompt and notice lifecycle finalizes once, cancellation propagates, offers are detached only for the releasing turn, and another request can use the gate afterward. Cover the executor-backed `/reset` and `/compress` paths.
- [ ] 3.2 Implement the tracked completion and shielded cleanup described in [design decision 4](design.md#decisions). Ensure the gate owner continues waiting for actual worker completion and pairs completed turn begin/end; release synchronously even if cleanup fails. Verify the new tests and relevant notice-queue, stop and confirmation regressions.

Record focused red evidence for 3.1 before implementing 3.2.

## 4. Document and verify

- [ ] 4.1 Update Telegram usage in `README.md` for `/resume` busy rejection and shared admission across authorized aliases, including ordinary deferral ownership. Do not change discovery, add configuration, or document isolated alias sessions.
- [ ] 4.2 Have one validation owner run the explicit no-VM file allowlist below after the implementation review and repairs, plus `.venv/bin/ruff check .`, `.venv/bin/vulture . vulture_whitelist.py --min-confidence 80` and `git diff --check`. Run the relevant focused files and both static checks after each meaningful code change. Record commands, exit statuses and excerpts for failures. Confirm all files are VM-free before invoking pytest; broaden only with explicitly reviewed file arguments. No live Telegram, provider or Lima calls are authorized.
- [ ] 4.3 Run `openspec validate fix-resume-admission --type change --strict` before archive; record the result. Respect separate authorization for verify, merge and archive.

Final local test allowlist:

```bash
.venv/bin/python -m pytest -q \
  tests/test_resume_command.py tests/test_resume_eligibility.py \
  tests/test_agent_controller_resume.py tests/test_active_model_resume_transport.py \
  tests/test_interactive_llm_recovery_regression.py tests/test_deferred_message.py \
  tests/test_telegram_session_commands.py tests/test_scheduled_notice_queue.py \
  tests/test_stop_cascade.py tests/test_pending_confirmations.py \
  tests/test_subagent_confirm_grants.py tests/test_telegram_command_surface.py \
  tests/test_manual_compress_7_1.py tests/test_manual_compress_7_3.py \
  tests/test_telegram_file_upload.py tests/test_main.py
```
