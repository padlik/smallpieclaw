## proposal Round 1

### 🟡 Addressed

- Independent OpenSpec review confirmed the scope. Carry mount-source coverage and preservation of scratch and per-call behavior into the design and delta.

### 🔴 Outstanding

## design Round 1

### 🟡 Addressed

- Independent review confirmed consistency with ADR-0015, ADR-0026 and ADR-0028. Keep the existing once-per-session requirement and amend the per-call clause directly for placement, cleanup and refusal.

### 🔴 Outstanding

## specs Round 1

### 🟡 Addressed

- Independent review confirmed that the delta preserves the baseline scratch, handoff, environment and mount contracts; no related capability needs an amendment for SEC-01.
- Separate follow-up: `session-log-management` still describes a read-only jail mount that ADR-0028 removed. Left unchanged.

### 🔴 Outstanding

## tasks Round 1

### 🟡 Addressed

- Independent review found no blockers. Made production wiring coverage and operator documentation explicit.
- Confirmed that the optional diagnostic copy exists in `builtin_tools/shell.py` (`_dump_nsjail_config`); retained the task to preserve it.

### 🔴 Outstanding

## design Round 2 — 2026-12-04

### 🟡 Addressed

- Independent review passed the anonymous-input design against the frozen proposal, ADRs and Linux spike. Reconcile the spec, ADR manifest and tasks with the no-named-file handoff before Apply.

### 🔴 Outstanding

## specs Round 2 — 2026-12-04

### 🟡 Addressed

- Independent review passed the revised delta against the frozen design and base spec. The old tempfile-cleanup scenario is replaced by descriptor closure, with independent stdin and fail-closed handoff requirements.

### 🔴 Outstanding

## tasks Round 2 — 2026-12-04

### 🟡 Addressed

- Independent review passed the revised tasks and ADR manifest. Only the reusable in-memory policy task carries over as complete; the anonymous handoff, runtime evidence, and documentation must be validated anew.

### 🔴 Outstanding

## Verify follow-up

- Task 1.3 and the design make diagnostic copies conditional on a verified host-only destination. The current launcher cannot verify such a destination, so it deliberately skips the copy and warns when the legacy option is enabled. No launch or diagnostic file is written by that path.
- The dedicated config-load error depends on recognizing the upstream nsjail startup diagnostic. An unrecognized diagnostic can produce a generic error; it does not cause a host retry.
- The 19 Linux cases exercise the production renderer, argument builder and anonymous-descriptor helper through a guest test launcher. Unit tests cover the production shell wrapper's subprocess wiring separately. Compatibility with upstream nsjail 2.9 was checked in a separate disposable build, not in the 19-case suite.
- Launcher spawn-error reporting is implemented: an OS error starting nsjail or its systemd-run scope wrapper returns a non-retryable launcher-start error, marked as not executed, naming the launcher and the OS error without argv, command or environment content.
