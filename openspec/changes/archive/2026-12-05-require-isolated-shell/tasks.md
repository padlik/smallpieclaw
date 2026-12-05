## 1. Configuration and startup

- [x] 1.1 Make `AgentConfig` and its parser default to `nsjail`; reject other explicit values with migration guidance. Test omission, exact acceptance, legacy values, and invalid types in config/startup tests.
- [x] 1.2 In `main.py` and `builtin_executor.py`, establish process-lifetime shell readiness from platform, launcher, temp paths, and builder prerequisites, without starting a test jail. Test startup degradation, unrelated tool availability, and the restart boundary; assert the warning identifies the missing prerequisite and calls for restart.
- [x] 1.3 Filter `shell` from model-native offers and textual discovery when startup readiness is false. Test both surfaces and verify the registered built-in returns a structured refusal with restart guidance.

## 2. Execution boundary

- [x] 2.1 Enforce isolation at the shared `shell` execution point, including confirmed dispatch. Remove host subprocess and PTY command interpretation; retain subprocess I/O only for the nsjail launch and preserve the SEC-01 handoff. Test that regular, approved, on-demand sub-agent, scheduled, and plan paths cannot invoke a host backend.
- [x] 2.2 Return a per-call failure for runtime missing launcher, failed launch, config preparation or jail setup; refuse known-unavailable calls without prompting. Test missing-then-restored nsjail, launch failure after discovery, config and setup failure, and success on a later call without restart or automatic replay.
- [x] 2.3 Preserve normal jailed exit statuses, stderr and consent modes. Test ordinary nonzero results, ambiguous launcher outcomes, launcher exit `137` without a timeout label, and host watchdog expiry (`tool_timeout`, exit `-1`) without disabling shell. Keep nsjail's per-call `time_limit` in place.

## 3. Migration and verification

- [x] 3.1 Update README, configuration examples and nsjail setup docs for strict backend selection, removed host PTY behavior, and when to restart versus retry.
- [x] 3.2 Run `ruff check .` and `vulture . vulture_whitelist.py --min-confidence 80`. Run an explicit non-VM pytest file allowlist covering configuration, startup, built-in dispatch, confirmation, discovery, scheduled jobs and plans. Record commands and results.
- [x] 3.3 With explicit approval for that run and its Lima fixture side effects, run the focused nsjail VM regression covering successful isolated launch and failure without host execution. If approval is not given, report the VM verification as outstanding.
- [x] 3.4 Run `openspec validate require-isolated-shell --type change --strict` before archive.
