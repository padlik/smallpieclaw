# Architecture

## Threading Model

The agent uses a hybrid async/threaded architecture:

```
┌─────────────────────────────────────────────────────────────┐
│  Main Thread (asyncio event loop)                           │
│  ┌─────────────────────────────────────────────────────┐    │
│  │  python-telegram-bot Application                     │    │
│  │  • All Telegram handlers (async)                    │    │
│  │  • Message dispatch → run_in_executor(agent.run)    │    │
│  │  • Callback queries (confirm/till-reset/deny)       │    │
│  └─────────────────────────────────────────────────────┘    │
└─────────────────────────────────────────────────────────────┘
         │                    ▲
         │ run_in_executor    │ run_coroutine_threadsafe
         ▼                    │
┌─────────────────────────────────────────────────────────────┐
│  Worker Threads (executor pool)                             │
│  ┌────────────────────────┐  ┌────────────────────────┐    │
│  │  Interactive agent task │  │  Sub-agent thread (N)  │    │
│  │  • AgentController.run  │  │  • SubAgentRunner.run  │    │
│  │  • Blocks on confirm    │  │  • Independent context │    │
│  │    via threading.Event  │  │  • Notifies via TG     │    │
│  └────────────────────────┘  └────────────────────────┘    │
└─────────────────────────────────────────────────────────────┘
         │
         ▼
┌─────────────────────────────────────────────────────────────┐
│  Background Threads                                         │
│  ┌─────────────────┐  ┌──────────────────────────────┐    │
│  │  Scheduler       │  │  MCP stderr drains (daemon)  │    │
│  │  • Single thread │  │  • One per stdio MCP server  │    │
│  │  • Spawns sub-   │  │  • Reads subprocess stderr   │    │
│  │    agent threads  │  │  • Logs: jsonl + prose (XDG)  │    │
│  └─────────────────┘  └──────────────────────────────┘    │
└─────────────────────────────────────────────────────────────┘
```

## Thread Safety Guarantees

| Component | Thread-safe? | Mechanism |
|-----------|-------------|-----------|
| `MemoryStore` | ✅ Yes | `threading.RLock` on all mutations |
| `TokenUsageRegistry` | ✅ Yes | `threading.Lock` on counters |
| `MCPManager` | ✅ Yes | Per-client `threading.Lock` |
| `SubAgentRegistry` | ✅ Yes | `threading.Lock` + `Event` |
| `ToolRegistry` | ⚠️ Read-mostly | Safe for concurrent reads; `register_mcp_tools()` and `unregister_mcp_server()` not called concurrently in practice |
| `AgentController` | ❌ No | One instance per interactive session; not shared between threads |
| `SubAgentRunner` | ❌ No | Each sub-agent gets its own instance; runs in its own thread |
| `Scheduler` | ✅ Internal | Own thread + Lock; callbacks execute in scheduler thread |

## Cross-Thread Communication

### Confirmation Flow (agent ↔ Telegram)

1. Agent thread reaches a dangerous action → creates `threading.Event`, stores pending state
2. Agent thread calls `event.wait(timeout=120)` — blocks
3. Telegram async callback (main loop) receives inline button press
4. Callback sets `_confirmation_result` and calls `event.set()`
5. Agent thread unblocks, reads result, proceeds or aborts

This is safe because:
- `Event.set()` is thread-safe (Python guarantees this)
- The pending state dict is only written by the agent thread before `wait()`, and read by the callback thread after `set()` — no concurrent mutation

### Extension Flow (step limit reached)

Same pattern as confirmation: agent blocks on `_extend_event.wait()`, Telegram callback sets the choice and signals.

### Notify from Worker → Telegram

Worker threads (sub-agents, scheduler callbacks) call `tg.send_message_to_users(text)` which internally uses `asyncio.run_coroutine_threadsafe(coro, loop)` to safely post onto the main asyncio loop.

## Module Dependency Graph

```
main.py (composition root)
├── config_schema.py (parse + validate)
├── llm_client.py (LLM providers)
├── agent_controller.py (ReAct loop)
│   ├── llm_client
│   ├── tool_index → tool_registry, llm_client
│   ├── memory_store
│   ├── mcp_client → tool_registry
│   └── builtin_executor
├── telegram_interface.py (bot UI)
│   ├── telegram_formatter.py (pure formatting)
│   ├── scheduler
│   ├── tool_registry
│   ├── skill_registry
│   └── mcp_client
├── scheduler.py (cron jobs)
│   └── builtin_executor (sub-agent spawning)
├── mcp_client.py (MCP servers)
│   └── tool_registry (Tool dataclass)
└── exceptions.py (error hierarchy)
    interfaces.py (Protocol contracts)
```

## Key Design Decisions

1. **Composition root pattern** — `main.py` constructs all objects and wires dependencies explicitly. No service locator or DI container.

2. **Raw config dict (transitioning to typed)** — `config_schema.py` provides typed dataclasses; migration from raw `cfg` dict is incremental.

3. **Single-user assumption** — One `AgentController` instance serves the interactive session. Sub-agents get independent `SubAgentRunner` instances.

4. **Process isolation for tools** — All tool execution (shell, scripts) runs in subprocesses with timeouts. The agent process itself never `exec()`s untrusted code.

5. **Resilience over correctness** — Broad `except Exception` blocks prevent daemon crashes at the cost of sometimes hiding bugs. The exception hierarchy in `exceptions.py` enables gradual narrowing.

## Model Metadata and Effort

[ADR-0052](adr/0052-enrich-advisory-models-with-explicit-pinned-effort.md) records the narrow exception for advisory public supplementation and deliberately selected run-pinned effort. It does not restore capability gates, ordinary per-call generation overrides, model fallback or model-dependent compaction.

### Independent sources and refresh

`main.py` wires the provider `ModelDiscovery`/`ModelCache`, independent `ModelsDevCatalog`, `ModelPreference`, `ModelEffortStore` and `ModelRegistry`. The provider cache (`models-cache.json`) alone owns discovered candidates; the public cache (`models-dev-cache.json`) stores normalized metadata, fetch time and optional ETag. Both live in the agent's XDG cache home. Deliberate model selection (`model-selection.toml`) and versioned typed effort intent (`model-effort.toml`) live separately in its protected XDG config home.

Registry refresh obtains one public snapshot per invocation independently of provider outcomes. Network work is outside the selection/admission lock; public refresh publication is serialized. Existing startup bootstrap rules still decide whether refresh runs; loading public cache alone never starts a fetch. No background polling is introduced.

`models_dev_fetch.py` uses a dedicated credential-free fixed-URL HTTPS client with no redirects, a 15-second cooperative deadline and 16-MiB decoded limit. Configured identities, private URLs and user data are not sent to models.dev. `models_dev_schema.py` decodes only normalized supported fields; `models_dev_cache.py` persists atomically, best-effort. Public read/fetch/decode/write failures produce sanitized log warnings, retain usable last-good metadata indefinitely and do not alter provider freshness, selection, saved effort or user-visible warning state. A successful replacement may remove entries; failed persistence does not discard the valid in-memory snapshot.

`models_dev_association.py` resolves an explicit literal `models_dev_provider`, then recognized official endpoint identity, then a unique exact normalized public endpoint. The exact upstream ID must match within that provider. Unknown overrides do not fall through; ambiguous/missing matches remain unenriched. Catalog endpoints are association data only, never inference destinations. OpenRouter remains an `openai` connection with its own configured endpoint, not a separate adapter.

The immutable effective metadata view fills only unknown provider fields; known false values win, and explicit `reasoning=false` suppresses conflicting controls. It includes separate context/input/output limits, modalities, tool/reasoning/temperature support and typed reasoning controls. Provider records and inventory storage are not rewritten. Telegram, prompts and model-selecting tool descriptions share this view without per-field provenance/pricing UI. Ordinary requests do not read live caches or derive gates, caps or compaction thresholds from metadata.

### Admission, persistence and transport

Effort intent is keyed by configured connection and exact upstream ID, not public catalog identity. Authorized changes validate and atomically save before publishing success under the registry's synchronization; default deletes that pair's override. Failed writes preserve old bytes and in-memory intent. Missing/invalid state defaults without repairing model selection; a deliberate valid save can recover corrupt effort storage. Refresh never rewrites intent.

Admission snapshots target, effective metadata and effective effort together under the registry lock, then resolves the owning credential once outside it. `RunModel` is immutable; `ProviderContext` carries the pin to the actual adapter. Unsupported/unmatched/removed choices resolve to effective default while saved intent remains intact. Every root, on-demand, plan, diagnostic and scheduled execution, including explicit targets, follows this rule. Automatic compaction uses the same pinned client with an independent zero-retry attempt state. Idle manual compression and resume own freshly admitted current-settings clients and close them on all exits; resume preserves checkpoint retirement at the main-send gate and completed-tool/attempt state rather than restoring an old effort.

Only actual `openai` adapters encode named `reasoning_effort`; official-cloud `ollama` encodes named/boolean `think`. Default omits the field. Anthropic/Google remain default-only, even where Google reuses an OpenAI payload helper. Budgets remain advisory, and exact dynamic named values need no model-family table. Ollama injects `think` into the serialized request after origin/auth/model/stream validation and before body/length rebuilding and attempt counting, avoiding restrictive SDK kwargs; conflicting serialized values fail before send. Provider rejection never authorizes altered-effort retries, probes or model fallback. Existing native/JSON compatibility retains the pin.

Graph extraction and embeddings retain their independently configured routes, credentials and wire policy, even for the same upstream name; neither reads conversational effort. See [operator commands and recovery](README.md#choosing-reasoning-effort-effort) for saved/effective/default behavior, exact choice spelling and offline operation.

## Graph-Based Memory (Optional Feature)

Graph memory is an **opt-in** feature that stores entities, relationships, and episodic memory in a LadybugDB graph database (embedded, community fork of KuzuDB). It is **disabled by default** — no overhead is incurred unless explicitly enabled.

### Activation

```toml
# config.toml
[graph_memory]
enabled = true
buffer_pool_mb = 256
# Graph extraction has its own route: all four fields are required when enabled.
# Nothing is inherited from [providers.*], the model catalog, the Main selection
# or [embeddings], and the extraction credential is sent only to extraction_base_url.
extraction_provider = "openai"                      # adapter: openai|anthropic|google|ollama
extraction_base_url = "https://api.openai.com/v1"
extraction_api_key  = "sec:graph_extraction_key"    # literal, env:VAR or sec:KEY (whole string)
extraction_model    = "gpt-example-mini"            # upstream model string, sent verbatim
```

The database path is not configurable: `db_path` under `[graph_memory]` is rejected at startup, and the store lives at `<XDG_DATA_HOME>/<agent_name>/graph_memory`. If any extraction field is missing or invalid (field names are logged, never values), graph memory is disabled with a warning while chat keeps working. Graph vectors use the separate four-field `[embeddings]` section (`provider`, `base_url`, `api_key`, `model`) with its own credential.

Install the optional dependency: `pip install ladybug`

### Architecture

```
[graph_memory] enabled = true
         │
         ▼
main.py calls create_graph_memory()
         │
         ├─ GraphMemoryStore (graph_memory.py)
         │    ├── LadybugDB (embedded graph DB)
         │    ├── Entity table   — semantic layer (people, tools, concepts)
         │    ├── Episode table  — episodic layer (timestamped interactions)
         │    ├── RELATES_TO rel — directed fact edges
         │    ├── HNSW vector index (embeddings from [embeddings] config)
         │    └── search() — hybrid: vector ANN + 1-hop graph expansion
         │
         └─ GraphMemoryWriter (background daemon thread)
              ├── Queue (fire-and-forget from caller)
              ├── LLM triplet extraction (configurable model, temperature=0.1)
              └── Writes to GraphMemoryStore on every N user turns
```

### Integration Points

| File | What changes |
|------|-------------|
| `react_loop.py` | `ReactContext.graph_memory` / `graph_memory_writer` fields; pre-injection of context before LLM call; user message enqueued after turn |
| `prompt_builder.py` | `graph_context_section` parameter; `{graph_context_section}` placeholder in template; graph memory rules added to agent instructions |
| `builtin_executor.py` | `memory_graph_search` and `memory_graph_store` built-in tools |
| `agent_controller.py` | `_graph_memory` / `_graph_memory_writer` fields; passed to `ReactContext` |
| `main.py` | Conditional init via `create_graph_memory()`; graceful fallback if `ladybug` not installed |

### Graceful Degradation

If `[graph_memory] enabled = false` (default), or if the `ladybug` package is not installed, the feature is silently skipped — `graph_memory` remains `None` on `ReactContext`, no graph context is injected, and the `memory_graph_*` tools return informative error messages.

### One-Time Backfill: LongTermMemory → Graph

Existing `LongTermMemory` entries (`data/longterm_memory.json`) are **not** automatically migrated into the graph. To seed the graph from those entries, run the one-time backfill CLI:

```bash
# Dry-run (no graph writes, no state update)
python backfill_graph_memory.py --config config.toml --dry-run

# Import everything (incremental — already-imported entries are skipped)
python backfill_graph_memory.py --config config.toml

# Re-import all entries regardless of prior state
python backfill_graph_memory.py --config config.toml --force

# Import only the first 20 entries
python backfill_graph_memory.py --config config.toml --limit 20
```

**Prerequisites:** `[graph_memory] enabled = true` in config.toml and `pip install ladybug`.
The main agent **must not** be running against the same `db_path` at the same time (single-process DB).

**How it works:**

1. Loads all `LongTermMemory` entries sorted oldest-first via `LongTermMemory.entries()`.
2. Filters out IDs already recorded in `data/graph_memory_backfill_state.json` (matching checksum).
3. For each remaining entry, runs the same LLM triplet-extraction pipeline used by `GraphMemoryWriter`.
4. Writes entities, facts, and an episode with `source="longterm_memory_backfill"`.
5. Saves the entry ID, SHA-256 checksum, episode ID, and timestamp to the state file atomically after each entry.

**Idempotency:** The state file (`data/graph_memory_backfill_state.json`) tracks imported entry IDs and content checksums. Rerunning is safe — unchanged entries are skipped. Use `--force` to reprocess all entries. The state file is written atomically (tmp file + `os.replace`) after each entry, so a partial run leaves no corrupt state.

**Fidelity note:** The graph stores *distilled* knowledge (extracted entities and facts), not verbatim transcripts. `Episode.content` is stored up to 2000 characters per entry; original LongTermMemory timestamps are preserved in the state file and episode text, but not in the graph schema's timestamp fields.
