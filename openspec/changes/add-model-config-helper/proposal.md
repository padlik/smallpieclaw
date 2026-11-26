## Why

Updating old model configuration by hand is repetitive and risks losing inherited embeddings and graph extraction settings. A small stdout-only helper can perform the mechanical work while leaving inspection and adoption entirely to the user.

## What Changes

- Add `python migrate_model_config.py`, with no parameters, reading `config.toml` in the current directory and printing suggested current TOML to stdout.
- Reconstruct provider connections and all four explicit fields for each of embeddings and graph extraction from the old configuration, following its effective inheritance and defaults without resolving secrets.
- Preserve unrelated configuration semantic values and credential references, not original formatting/comments. Explain removed, missing or ambiguous settings using TOML comments; do not silently rename the old context limit to a compaction threshold with different semantics.
- Send safe read/parse/structurally unsupported-input errors to stderr with a nonzero exit code; do not write partial output on failure.
- Make no file writes, network calls or interactive requests. Do not process scheduler files, activate settings, or touch model selection/cache state.
- Narrow the existing prohibition of conversion tooling to permit this explicitly invoked helper; daemon validation still rejects old configuration without converting it. Startup errors remain unchanged and do not mention the helper; discoverability belongs in the README.

## Capabilities

### New Capabilities

- `model-config-helper`: Parameter-free, offline, stdout-only generation of suggested configuration, including provider, embeddings and graph-memory transformations.

### Modified Capabilities

- `provider-model-catalog`: Permit the standalone suggestion helper while retaining strict startup rejection of legacy model tables and the existing `/models` selection workflow.

## Impact

- New standalone `migrate_model_config.py` and focused unit/subprocess tests.
- Update README manual-upgrade instructions with the optional helper, review/redirection guidance and warning behavior.
- Use the existing Python/TOML stack; no new dependencies, daemon changes, scheduler changes, or storage-layout migration changes.
- Planning and implementation remain small: fewer than 20 implementation tasks.
