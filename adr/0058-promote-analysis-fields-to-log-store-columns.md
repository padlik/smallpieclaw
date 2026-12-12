# Promote analysis fields to log store columns

## Status

Accepted, supersedes ADR-0025 (partial — the set of wide columns and indexes only)

## Date

2026-12-12

## Supersedes

ADR-0025 (partial — the eight wide columns and their indexes). The SQLite WAL store, single-writer queue, `extra` JSON column, `search_text` column and 30-day retention remain in force.

## Context

ADR-0025 stores eight wide columns and puts every other field in `extra`. The fields introduced or promoted by ADR-0057 (`boot_id`, `call_id`, `parent_call_id`, `step`, `tool`, `error_type`, measures) are the keys of nearly every analysis query. Kept in `extra`, they need `json_extract` in every predicate, cannot be indexed cheaply, and invite type drift between rows.

## Considered Options

- Keep them in `extra` and add expression indexes: works for lookups, but every query and every reader must know the JSON paths.
- Rebuild the table with a new schema: requires migrating or discarding existing rows.
- Add columns in place with `ALTER TABLE ADD COLUMN` and leave old rows untouched.

## Decision

The store gains sixteen columns: correlation (`boot_id`, `call_id`, `parent_call_id`, `step`), classification (`tool`, `server`, `model`, `provider`, `error_type`, `outcome`, `introspection`) and measures (`dur_ms`, `exit_code`, `http_status`, `tokens_in`, `tokens_out`), with indexes on `boot_id`, `call_id`, `tool` and `error_type`. Existing stores are upgraded in place at startup; old rows keep their fields in `extra` and NULL in the new columns, except `introspection`, which is `NOT NULL DEFAULT 0`. Integer columns accept only integers; other values stay in `extra`. The legacy record key `exit` is stored as `exit_code`. Readers see the same flat record shape as before.

## Consequences

- Good, because the common analysis questions are indexed equality predicates, ready for a later SQL access tool.
- Good, because no data migration is needed and the upgrade is idempotent.
- Bad, because old and new rows differ: filters on promoted fields must also consider `extra` for old rows (the `log_query` tool filter does this).
- Bad, because readers relying on the `exit` field must use `exit_code`.
- Bad, because a downgraded release ignores the new columns, so their values are not visible to it.
