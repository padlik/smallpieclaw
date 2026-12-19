# ADR Review Manifest

- Status: completed
- Review date: 2026-12-19

## Review Summary

ADR review completed for this change. `/status` gains a read-only display projection of the active selection (design D1). It reuses the registry's existing routing and effective-effort rules and performs no admission, credential resolution, refresh, or write. This is a tactical presentation addition inside existing boundaries, not a new durable commitment.

## In-Force ADRs Reviewed

All supersessions affecting these ADRs are partial, so the remaining parts stay in force.

- ADR-0034, as partially superseded by ADR-0038/0039/0040/0041/0042/0043/0044: the registry owns model metadata and selection. The projection reads registry state only.
- ADR-0040, as partially superseded by ADR-0045/0046/0052: the advisory cache stays separate from deliberate selection, and metadata is supplemented from the public snapshot. The projection shows advisory metadata without gating anything.
- ADR-0041: exact selectors are admitted once. `/status` never admits a selector and never calls the credential-resolving pin.
- ADR-0036, as partially superseded by ADR-0038/0039/0041/0052: running pins stay run-scoped. The effort line is labelled "new runs", and running pins are not read or changed.
- ADR-0052: effective effort is the saved intent when it is still encodable, otherwise default. The effort line shows that value.

## New Durable ADRs Created

None. No major durable architectural decisions were introduced and no repository-level ADR files were created.
