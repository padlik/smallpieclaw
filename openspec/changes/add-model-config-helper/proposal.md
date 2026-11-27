## Why

Updating old model configuration by hand is repetitive and risks losing inherited embeddings and graph extraction settings. A small stdout-only helper should reduce that work while preserving the original file's structure and comments so users can review each replacement beside its source.

## What Changes

- Add `python migrate_model_config.py`, with no parameters, reading `config.toml` in the current directory and printing suggested current TOML to stdout.
- Reconstruct provider connections and all four explicit fields for each of embeddings and graph extraction from the old configuration, following its effective inheritance and defaults without resolving secrets.
- Preserve every original line in its original order, including existing comments, whitespace, blank lines and section order. Leave unrelated content verbatim rather than rebuilding the file from parsed values.
- Retain deprecated or superseded settings in place as commented blocks, enclosed by explanatory comment headers and footers. Put replacement fields beside their original settings and add missing fields within their relevant sections; do not silently rename the old context limit to a compaction threshold with different semantics.
- Place generated provider connections immediately after the commented original `[providers.<provider_name>]` section, grouping all connections for that provider at that location rather than inserting them beside deprecated `[[models]]` blocks.
- Pass current-shape input through unchanged, including its formatting and comments. Keep the existing inheritance, connection grouping, unused-account preservation and auxiliary-service reconstruction rules unchanged.
- Preserve original credential references and original text, including sensitive text retained inside commented deprecated blocks. Treat stdout as sensitive; newly generated explanations and errors must never echo input values, credentials or reference names.
- Send safe read/parse/structurally unsupported-input errors to stderr with a nonzero exit code; do not write partial output on failure.
- Make no file writes, network calls or interactive requests. Do not process scheduler files, activate settings, or touch model selection/cache state.
- Narrow the existing prohibition of conversion tooling to permit this explicitly invoked helper; daemon validation still rejects old configuration without converting it. Startup errors remain unchanged and do not mention the helper; discoverability belongs in the README.

## Capabilities

### New Capabilities

- `model-config-helper`: Parameter-free, offline, stdout-only generation of line-preserving, annotated configuration suggestions, including provider, embeddings and graph-memory transformations.

### Modified Capabilities

- `provider-model-catalog`: Permit the standalone suggestion helper while retaining strict startup rejection of legacy model tables and the existing `/models` selection workflow.

## Impact

- Revise the pending standalone `migrate_model_config.py` implementation and its focused unit/subprocess tests to preserve source text while reconstructing the same active configuration values.
- Update README manual-upgrade instructions with the optional helper, in-place annotations, preservation guarantees, sensitive retained text, review/redirection guidance and warning behavior.
- Use the existing Python/TOML stack; no new dependencies, daemon changes, scheduler changes, or storage-layout migration changes.
- Planning and implementation remain small: fewer than 20 implementation tasks.
