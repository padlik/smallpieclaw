## 1. Host-only nsjail policy

- [x] 1.1 Add focused tests and replace the on-disk reusable policy cache with thread-safe host-memory caching. Verify reuse across calls and unchanged mounts, command, timeout, working directory, and environment flags.
- [x] 1.2 Render per-call config in memory and give the shell launcher ownership of a fresh Linux anonymous descriptor. Use `--config /proc/self/fd/N` for direct and scope-wrapped launches, passing only that extra descriptor and preserving stdin. Replace the superseded named-file prototype, its mount-topology checks, private launch-directory wiring, and obsolete tests. Preserve Python 3.9 and nsjail 2.9 compatibility.
- [x] 1.3 Add focused refusal and lifecycle coverage: close the host descriptor on partial preparation, launch failure, command failure, timeout, and success. Report anonymous-input or nsjail config-load failures with actionable guidance, without launching the command or retrying it on the host. Preserve optional setup-failure diagnostics as rendered text to a verified host-only destination; when no such destination can be verified, deliberately skip the copy and warn. Never use a diagnostic as input.

## 2. Regression evidence

- [x] 2.1 Verify the real Linux handoff through direct and scope-wrapped launches, including independent command stdin, descriptor absence in the jailed command without reading config data, unchanged scratch persistence and host-readable handoff. Record the nsjail version or build provenance and whether each launch path ran or skipped. Include 2.9 compatibility evidence.
- [x] 2.2 Run `ruff check .`, `vulture . vulture_whitelist.py --min-confidence 80`, the focused `tests/test_nsjail_config.py` and `tests/test_builtin_executor.py` suites, and the real Linux lane in `tests/nsjail/test_nsjail_config_e2e.py`. Run the complete applicable test suite against the revised implementation; the earlier named-file verification does not count.
- [x] 2.3 Update the existing sandbox documentation for anonymous config handoff, the operator-facing error and remedy, and the optional diagnostic copy.
- [x] 2.4 Run `openspec validate protect-nsjail-policy --type change --strict` against the revised artifacts before archive.
