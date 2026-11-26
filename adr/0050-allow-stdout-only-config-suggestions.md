# 0050-allow-stdout-only-config-suggestions

## Status

accepted, supersedes ADR-0044 (partial; see Supersedes)

## Date

2026-11-26

## Supersedes

ADR-0044 only insofar as its blanket prohibition excludes an explicitly invoked, stdout-only config suggestion helper. Retain daemon rejection/no automatic conversion, all scheduler retirement rules, and all other live clauses. Do not revive the removed preview/apply/recover tool.

## Context

The user wants less repetitive manual transcription, including effective embeddings and graph extraction settings, but explicitly rejects file-writing or activation machinery. ADR-0044's compatibility retirement remains appropriate for the runtime; a separate suggestion-only command needs a narrow exception.

## Considered Options

- Continue exclusively manual transcription: retains the prohibition but duplicates mechanical work.
- Restore a migration/apply workflow: unwanted writes, activation and complexity.
- Permit only an offline stdout helper: chosen to reduce manual work without adding runtime compatibility.

## Decision

Permit `python migrate_model_config.py`, without arguments, to read only cwd config.toml and print suggested current TOML plus warning comments. It does not write files, read scheduler/retired settings, resolve credentials, access the network, activate settings or change preferences/cache. Existing startup errors remain unchanged. Suggestions reconstruct legacy service inheritance into explicit fields; current runtime service independence and model-selection boundaries remain unchanged.

## Consequences

- Good: mechanical transcription is reduced while the user controls inspection and adoption.
- Bad: stdout contains configuration secrets/references and suggestions can still require manual edits; documentation must warn accordingly.
- Follow-up: implement focused no-side-effect/legacy-inheritance tests and README guidance only through the approved change.
