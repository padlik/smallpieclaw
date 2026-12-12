# Section the vault and read it once at boot

## Status

Accepted, supersedes ADR-0003 (partial — flat vault layout only)

## Date

2026-12-12

## Supersedes

ADR-0003 (partial — vault file layout: a flat TOML table of string values). The choice of TOML as the vault format remains in force.

## Context

ADR-0003 made the vault a flat TOML table where every value is a string. The flat layout cannot tell a credential from a plain setting such as a host URL or a user name. Every value is therefore treated as a credential: each is masked in logs (which hides useful operational facts) and each `secret_get` call needs operator confirmation, even for harmless settings.

The vault is also read again after startup in several places, including each `secret_get` call, provider catalog refreshes, auxiliary credential resolution and read-time masking in the log tools. A value set that can change at run time makes the masking set unstable, and it prevents keeping the vault unavailable after startup (for example encrypted, a possible future option).

## Considered Options

- Keep the flat table and add a separate allowlist of non-secret keys: two files to keep consistent, and a forgotten entry silently changes behaviour.
- Mark values inline (prefix or suffix convention): a custom syntax inside TOML strings, easy to get wrong.
- TOML sections `[secrets]` and `[values]` in the same file, read once at boot: the kind of each value is visible where it is defined, and a real TOML parser validates it.

## Decision

The vault file has two optional tables: `[secrets]` for credentials and `[values]` for plain settings; every entry is a string. The file is read once at startup into an immutable snapshot; `sec:` resolution and `secret_get` use the snapshot and never reopen the file. A flat legacy vault is still accepted and treated as all secrets, with one startup warning per process. Any other table, a key present in both sections, or a non-string value is a startup error that names the offending key or table.

`[secrets]` values join the log masking set and keep confirmation-first `secret_get`; `[values]` entries are neither masked nor confirmed. A key not in `[values]` always goes through confirmation, so the model cannot probe which secret names exist.

## Consequences

- Good, because plain settings stay readable in logs and are available to the agent without a confirmation round trip.
- Good, because the masking set and lookups are stable for the life of the process, and the vault can be unavailable after boot.
- Bad, because vault changes need a restart.
- Bad, because rolling back to a release before this decision requires restoring a flat vault: earlier releases reject table values.
- Follow-up: README migration section for sectioning an existing vault.
