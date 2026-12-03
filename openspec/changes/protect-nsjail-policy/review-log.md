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
