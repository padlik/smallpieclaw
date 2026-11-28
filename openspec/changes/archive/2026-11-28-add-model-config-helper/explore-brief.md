# Config helper: agreed scope

`python migrate_model_config.py`, without parameters, reads only `./config.toml` and prints suggested current TOML to stdout. It reduces manual work; it does not install or activate configuration. Scheduler conversion, output files, interactive prompts, network requests, credential resolution, cache/preference changes, and runtime compatibility are excluded.

Rejected: scheduler support (user removed it), strict deployability gates, output directories, migration orchestration, and placeholders for settings recoverable from the old file.

| Input | Output commitment |
| --- | --- |
| Legacy providers plus model overrides | Current connections with only type, credential source, endpoint and timeout; distinct effective connections remain distinct |
| Model selection, fallback, tuning, capability and context metadata | No hidden runtime replacements; explanatory TOML comments |
| Old context limit | Explain changed compaction semantics rather than silently rename |
| Embeddings | Explicit provider, base_url, api_key and model using verified old precedence/defaults |
| Graph memory | Explicit extraction_provider, extraction_base_url, extraction_api_key and extraction_model; preserve other settings |
| Unrelated sections and credential references | Preserve semantic values; do not read environment values or vaults |
| Missing/ambiguous settings | Safe warning comments, not fabricated credentials or models |
| Read/parse/unsupported structural failures | Nonzero status, safe stderr, no partial stdout |

Flow: CLI reads TOML -> pure transformation follows old inheritance -> TOML serialization with comments -> one stdout publication. No application startup or provider clients.

Current provider-model-catalog prohibition must be narrowed to allow this opt-in helper while keeping daemon rejection/no automatic conversion intact. Selection remains through `/models`.

Implementation choices to settle in design from source evidence: exact legacy inheritance, deterministic connection IDs/grouping, and warning placement. No open user-facing scope questions. Keep the implementation checklist below 20 tasks.
