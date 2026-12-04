## Why

The host reloads reusable nsjail policy from storage exposed through a writable jail mount. SEC-01 calls for a host-only policy boundary to preserve the integrity of later launches.

## What Changes

- Keep reusable policy and per-call launch configuration outside the sandboxed command's reach.
- Preserve the existing scratch and handoff behavior and per-call config cleanup.
- Leave shell backend availability and fallback (SEC-02/03) out of scope.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `nsjail-shell-sandboxing`: require host-only launch policy without changing the existing scratch contract.

## Impact

Affects nsjail config generation and launch-file lifecycle, with focused unit and Linux sandbox regression coverage. No new public setting or dependency.
