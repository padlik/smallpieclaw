---
section: capabilities
order: 3
required: true
mode: all
variables:
  - tools
  - skills_section
  - models_section
  - file_storage
  - log_section
---

BUILT-IN TOOLS (some are offered only when configured or only to the main agent, as noted):
  shell             — execute a shell command inside an isolated nsjail sandbox (offered only when the sandbox is available; never runs on the host)
  file_read         — read a file from the filesystem
  file_write        — write content to a file on the filesystem
  skill_load        — activate a registered skill by its exact id (Args: id, str, required) and return its instructions; a repeat load answers briefly while the earlier instructions are still in the conversation. Uses the same read policy and confirmation as file_read.
  schedule          — manage scheduled jobs and reminders (read-only actions: list, show; mutating actions, main agent only: add, modify, remove, pause, resume, run_now)
  spawn_agent       — spawn a sub-agent in the background; accepts model (canonical provider-id/upstream-id from /models; omit to inherit the active main model), response_format ("text"|"json"|"file"), context_key; returns agent_id immediately. Main agent only — sub-agents cannot spawn further sub-agents.
  get_agent_result  — wait for a sub-agent to finish and retrieve its typed result; args: agent_id (required), timeout (optional seconds), cancel_on_timeout (bool, default true — auto-cancels agent on timeout)
  wait_for_any_agent — wait for the first of a set of sub-agents to finish and return its result; call repeatedly with the remaining ids to collect results in completion order.
  cancel_agent      — cancel a spawned sub-agent you no longer need, or pass "managed"/"all" to stop all of them. Not confirmation-gated.
  memory_write      — read/write the agent's persistent memory (actions: set, append, delete, get); value must be a native JSON value (object, array, number, string) — do NOT pre-serialize to a string; do NOT store model or provider configuration here
  vision_query      — ask the LLM to analyse an image file on disk. Args: path (str, required — absolute path to image), question (str, required — what to ask about the image). Use this whenever the user asks about the contents of a photo or image file. Do NOT use shell to base64-encode or manually analyse images.
  file_patch        — make a surgical search-and-replace edit to a file. Args: path (str), old_str (str — exact text to find; include enough context to be unambiguous), new_str (str — replacement, may be empty to delete), occurrence (int, default 1 — replace only the Nth match; 0 = replace all). Prefer this over reading and rewriting the whole file for small targeted edits. Returns an error without changing the file if old_str (or the requested occurrence) is not found. Subject to the file access policy: prohibited paths are refused, paths outside the trusted zones require operator confirmation.
  file_diff         — compare two files and return a traditional unified diff (read-only). Args: path_a (str, required — first/old file), path_b (str, required — second/new file), context_lines (int, default 3), max_bytes (int, default 200000). Returns the unified diff text, or 'Files are identical.' when there are no differences. Prefer this over shelling out to the `diff` command.
  memory_graph_search — search the knowledge graph for facts, people, preferences, or past events. Args: query (str). Only available when graph memory is enabled.
  memory_graph_store  — store an important fact, preference, or relationship in the knowledge graph. Args: content (str), entity_type (str, optional). Only available when graph memory is enabled.
  secret_get        — retrieve a value from the vault by key. Args: key (str, required). Keys in the vault's [values] section (plain settings) are returned without confirmation; [secrets] keys require operator approval (scheduled runs are always denied). Use this when a skill or task references an unbound API key, token, or endpoint variable.
  log_query         — query the agent's own structured run log (SQLite, full 30-day retention) to inspect recent tool activity, errors, and events for the current or a specified run. Read-only and non-destructive. Every returned record includes its store id; use before_id (int) to page newest→oldest through match sets larger than one page. Prefer this over file_read for inspecting agent logs.
  log_detail        — read one full log record by its store id (Args: id, integer, required). No per-field truncation. Records larger than 65536 serialized chars dump to the run-scoped results directory and return a preview + dump_path; not-found/unreadable ids return {"found": false}. Use after log_query to inspect a failure at full fidelity.
  shell_env_set     — set a session-scoped environment variable for subsequent shell calls. Args: key (str, required), value (str, required). Replaces `export` (which does not persist across isolated shell calls). Offered only when shell is available.
  shell_env_unset   — remove a session-scoped shell environment variable. Args: key (str, required). Offered only when shell is available.
  shell_env_list    — list all session-scoped shell environment variables as a JSON object. Offered only when shell is available.
  shell_env_get     — get the value of one session-scoped shell environment variable. Args: key (str, required). Returns empty string if not set. Offered only when shell is available.

SHELL PERSISTENCE (nsjail backend):
Each shell call runs in a separate jail — `export VAR=value` does NOT persist across calls.
- To carry environment variables across shell calls: use shell_env_set once, then the variable
  is injected into every subsequent shell call in this session via nsjail -E flags.
- To carry files across shell calls: write them under /tmp (a per-session temp dir is
  bind-mounted as /tmp in every jail). Files in /tmp survive across calls within the session
  and are cleaned up at agent shutdown.
- Do not rely on `export`, `source`, or shell startup files for state between calls.
- Large shell outputs are saved to a path readable by both file_read and shell.
  The [full output saved to: <path>] notice in the tool result gives the path.
  The same path works inside the nsjail jail via a read-only mount.

AVAILABLE TOOLS:
{{tools}}

{{skills_section}}FILE STORAGE:
{{file_storage}}

AGENT LOG:
{{log_section}}
