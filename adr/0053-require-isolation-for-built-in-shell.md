# 0053-require-isolation-for-built-in-shell

## Status

accepted, supersedes ADR-0012 (partial; see Supersedes)

## Date

2026-12-04

## Supersedes

ADR-0012 only in its treatment of nsjail as an optional backend and Decision 3's confirmation fallback when nsjail is inactive. Preserve its confirmation decisions for isolated calls and do not revive the mount behavior superseded by ADR-0016. This record neither reopens ADR-0011 nor changes ADR-0027's consent-grant rules.

## Context

ADR-0012 introduced nsjail alongside two unconfined backends. SEC-02 and SEC-03 show why opt-in isolation and fallback cannot guarantee that model-requested commands are isolated. Confirmation controls consent, not containment. SEC-01's protected policy handoff remains in force.

## Decision

The built-in shell tool runs commands only through a supported isolation backend. Today nsjail is the only one, selected explicitly or by default; other explicit values are invalid. Remove unconfined host subprocess and PTY backends rather than retaining them behind approval. The launcher may use a subprocess to start nsjail, not to interpret the command on the host.

Missing startup prerequisites leave shell unavailable until restart. After initialization, a failure to prepare or establish an individual jail fails that invocation, without host fallback or automatic replay. A later call can try again.

## Consequences

- Every shell caller, including a confirmed call, has the same isolation requirement.
- Installations without usable nsjail retain other agent tools but lose shell. Existing explicit host backend selections require migration.
- Runtime availability is per invocation after successful initialization; startup readiness is not proof a specific jail will launch.
