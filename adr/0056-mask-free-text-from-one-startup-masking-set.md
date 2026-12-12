# Mask free text from one startup masking set

## Status

Accepted, supersedes ADR-0028 (partial — the source of shell output artifact redaction only)

## Date

2026-12-12

## Supersedes

ADR-0028 (partial — shell output artifacts keep "vault-secret redaction"; the source becomes the shared masking set defined here, which excludes `[values]` entries). All other ADR-0028 decisions remain in force. This ADR also refines the redaction step of ADR-0004's shared processor chain; ADR-0004 did not decide the source or scope of redaction, and its decisions remain in force.

## Context

The current implementation and the `structured-event-logging` spec take masking values from the vault only (`main._read_vault_secrets`). Credentials supplied directly in configuration (for example an `env:` provider key), MCP server `env`/`headers` values and OAuth tokens obtained at run time are never masked. The write-time redactor masks every field of the record (`agent_logging._make_redactor`), and read-time masking in the log tools builds its own list by re-reading the vault file (`secrets_log._current_vault_secrets`), so the two lists can drift. Masking every field lets a secret that happens to occur inside a generated identifier alter it, and read-time masking has no minimum length, so short secrets can alter identifiers and codes used as equality keys. One emitter (`tool_formatting._compact_args_repr`) truncates argument values before redaction, which can leave a prefix of a secret in the log.

ADR-0055 makes the vault a snapshot read once at boot and separates `[values]` from `[secrets]`, so the masking source has to be redefined anyway.

## Considered Options

- Separate needle lists per consumer: simple locally, but the consumers drift apart.
- Pattern-based detection of credentials: catches unknown secrets but produces false positives that destroy log content; possible later as a backstop.
- One registry built at startup and extended only by runtime-registered tokens, masking free-text fields only, before any truncation.

## Decision

A single `SecretRegistry` is built at startup from `[secrets]` vault values, configuration fields declared as credentials, and all MCP `env`/`headers` values. It is extended at run time only through explicit registration (OAuth tokens). Every masking consumer uses it: log records mask values of at least six characters; shell output, shell output artifacts and log-tool read-time masking mask every non-empty value. Masking runs in the shared processor chain on free-text fields only; a fixed list of generated fields (identity, correlation, classification and measure fields) is never altered. Field caps are applied after masking, and emitters must not truncate before logging. Credential configuration fields must be declared; a test fails on an undeclared field whose name looks like a credential.

## Consequences

- Good, because credentials from every source are masked by one consistent set.
- Good, because correlation and classification fields stay exact for equality queries.
- Bad, because a secret placed by code into a never-masked field would not be masked; those fields hold only values our code generates, and the list is fixed and tested.
- Bad, because secrets shorter than six characters are not masked in log records; the operator is warned at startup with key names.
- Bad, because `[values]` entries are no longer masked in shell output artifacts; operators must keep credentials in `[secrets]`.
