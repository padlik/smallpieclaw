## 1. Host-only nsjail policy

- [ ] 1.1 Add focused tests and replace the on-disk reusable policy cache with thread-safe host-memory caching. Verify reuse across calls and unchanged mounts, command, timeout, working directory, and environment flags.
- [ ] 1.2 Add focused placement, refusal, and production wiring tests. Pass an explicit private directory under the agent state home from `main.py` through `BuiltinExecutor` to the builder. Verify that per-call launch files stay outside every resolved mount source, including read-only and operator-configured mounts, and that unsafe or unavailable storage returns a policy-storage error without launching either backend.
- [ ] 1.3 Add lifecycle tests and ensure per-call files are removed after success, execution failure, and timeout, and that partial files are removed on config-build failure. Preserve existing optional host-only diagnostic copies without using them as policy input.

## 2. Regression evidence

- [ ] 2.1 Extend the real Linux nsjail suite with benign checks that reusable policy and active launch files are not visible through jail mounts, scratch writes persist between calls, and the host can read a file written to the handoff directory. Exercise actual launch-file placement rather than copying the config to an unrelated location for this check.
- [ ] 2.2 Run `ruff check .`, `vulture . vulture_whitelist.py --min-confidence 80`, the focused `tests/test_nsjail_config.py` and `tests/test_builtin_executor.py` suites, and the real Linux lane in `tests/nsjail/test_nsjail_config_e2e.py`. Record whether the Linux assertions ran or were skipped; a skip does not verify isolation. Run the complete applicable test suite before declaring implementation complete.
- [ ] 2.3 Document the policy-storage error and its operator-facing remedy in the existing sandbox documentation.
- [ ] 2.4 Run `openspec validate protect-nsjail-policy --type change --strict` before archive.
