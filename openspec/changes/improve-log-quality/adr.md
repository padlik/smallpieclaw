# ADR Review Manifest

- Status: completed
- Review date: 2026-12-12

## Review Summary

ADR review completed for this change. Four durable decisions were recorded as new repository-level ADRs; each partially supersedes an earlier ADR, whose file was left unchanged.

## In-Force ADRs Reviewed

- ADR-0002 / ADR-0003 — vault secret manager and TOML vault format (0003 supersedes 0002); flat layout partially superseded by ADR-0055 (TOML format stays).
- ADR-0004 — structlog structured-primary logging; in force; its redaction step is refined (not superseded) by ADR-0056.
- ADR-0028 — agent dot-home and closed XDG state; shell output artifact redaction source partially superseded by ADR-0056.
- ADR-0023 — record-exactly-once lifecycle logging and component log isolation; taxonomy size and event fields partially superseded by ADR-0057.
- ADR-0025 — SQLite WAL store for structured logs; wide-column set partially superseded by ADR-0058.
- ADR-0032 — list/detail split for log introspection; respected (the 65,536-character `err` cap matches its detail bound), not superseded.
- ADR-0034 — provider catalog owns model metadata; respected (refresh reports keep specific failure codes).
- ADR-0019 — XDG state layout; respected (store location unchanged).

## New Durable ADRs Created

- [ADR-0055: Section the vault and read it once at boot](../../../adr/0055-section-the-vault-and-read-it-once-at-boot.md) — partially supersedes ADR-0003.
- [ADR-0056: Mask free text from one startup masking set](../../../adr/0056-mask-free-text-from-one-startup-masking-set.md) — partially supersedes ADR-0028; refines ADR-0004's redaction step.
- [ADR-0057: Correlate lifecycle events by identifiers](../../../adr/0057-correlate-lifecycle-events-by-identifiers.md) — partially supersedes ADR-0023.
- [ADR-0058: Promote analysis fields to log store columns](../../../adr/0058-promote-analysis-fields-to-log-store-columns.md) — partially supersedes ADR-0025.

Error-cause rules (D8), noise reduction (D9), introspection marking (D10) and the startup warning digest (D11) are tactical and are captured by the specs only.
