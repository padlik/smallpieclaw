"""
builtin_executor.py
-------------------
Always-available built-in tools, injected into every agent run. See BUILTIN_TOOLS in
builtin_tools/descriptors.py for the full current list.

Dangerous operations (destructive commands, sensitive file access, any write)
require explicit user confirmation before execution. When confirmation is
needed, execute() returns {"requires_confirmation": True, "token": ..., ...}
and the caller is expected to call confirm(token) or cancel(token) after the
user responds.

Error classification contract implemented by the builtin_tools/* handlers
(Phase 3: Agent Recovery):
    * Transient (retryable): tool_timeout, network_error, syntax_error.
    * Planning (no retry, needs alternative approach): wrong_model_for_task,
      fundamentally_wrong_approach, impossible_with_current_tools.
    * Fatal (no retry, environment/fix required): permission_denied,
      file_not_found, command_not_found.

Result dicts produced by built-in tools include the following recovery fields:
    - error_type: kebab-case error identifier (empty string on success).
    - recoverable: whether the error might succeed on retry (False on success).
    - suggestion: human-readable recovery hint (empty string on success).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import secrets
import shutil
import sys
import threading
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Callable, Optional

import structlog

import agent_logging
from tool_formatting import failure_err_text, masked_args_repr
from builtin_tools.agents import AgentTools
from builtin_tools.context_io import (
    _save_context,  # noqa: F401  re-exported for tests
    _validate_context_key,  # noqa: F401  re-exported for tests
)
from builtin_tools.context_profile import exec_context_profile
from builtin_tools.descriptors import BUILTIN_TOOLS, BuiltinTool
from builtin_tools.files import FileTools
from builtin_tools.memory import MemoryTools
from builtin_tools.patterns import (
    _is_dangerous_shell,  # noqa: F401  re-exported for tests
)
from builtin_tools.schedule import exec_schedule
from builtin_tools.secrets_log import LogQueryTools, SecretsTools
from builtin_tools.shell import ShellTools
from builtin_tools.skills import (
    CHECKED_FILE_KEY,
    CHECKED_PATH_KEY,
    SKILL_LOAD_DENIED_KEY,
    exec_skill_load,
    file_identity,
    full_load_description,
    is_skill_load_pending,
    run_full_load,
)

from vault import VaultSnapshot
from xdg import xdg_paths
from builtin_tools.shell_env import ShellEnvTools
from config_schema import AgentConfig, ExecutorPaths
from nsjail_config import NsjailConfigBuilder
from outcome_utils import with_execution
from path_policy import PathVerdict
from builtin_tools.text_utils import (
    _truncate_output,  # noqa: F401  re-exported for tests
    _truncate_tail,  # noqa: F401  re-exported for tests
)

if TYPE_CHECKING:
    from confirmation import ConfirmationManager
    from context_monitor import ContextMonitor
    from prompt_registry import PromptRegistry
    from path_policy import PathPolicy

from sub_agent_supervisor import (
    SubAgentSupervisor,
    SupervisionOptions,
)

slog = agent_logging.get_logger(__name__)

#: Log-inspection tools (design D10): every record of their calls carries
#: ``introspection=1``, and their arguments are logged only as a fingerprint.
INTROSPECTION_TOOLS = frozenset({"log_query", "log_detail"})


def _args_fingerprint(args: dict) -> str:
    """Return ``fp=<12 hex>``: SHA-256 of the canonical JSON arguments."""
    canonical = json.dumps(
        args, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str,
    )
    return "fp=" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:12]


def _introspection_rows(tool_name: str, result: dict) -> int:
    """Return the number of records an introspection result delivered."""
    try:
        payload = json.loads(result.get("output") or "{}")
    except (TypeError, ValueError):
        return 0
    if not isinstance(payload, dict):
        return 0
    if tool_name == "log_detail":
        return 1 if payload.get("found") else 0
    records = payload.get("records")
    return len(records) if isinstance(records, list) else 0

logger = logging.getLogger(__name__)


def scheduled_approval_denied(tool_name: str) -> dict:
    """Noninteractive denial for a scheduled operation that would need operator approval.

    Returned before any grant lookup, token staging, or confirmation prompt
    (isolate-job-execution, design decision 2).
    """
    return with_execution({
        "success": False,
        "output": "",
        "error": (
            f"{tool_name}: scheduled_approval_denied — this operation needs operator "
            "approval, which a scheduled job cannot request."
        ),
        "exit_code": -1,
        "error_type": "scheduled_approval_denied",
        "recoverable": False,
        "suggestion": (
            "Use a default-allowed directory (workspace, downloads, results) or a "
            "non-destructive alternative; otherwise ask the operator to run this step "
            "interactively or add the directory to allowed_dirs."
        ),
    }, "refused")


@dataclass
class PendingConfirmations:
    """Locked staging area for pending confirmation tokens.

    Encapsulates ``_pending`` (token → (tool_name, args)), ``_zone_paths``
    (token → directory whose grant was requested), and ``_scope`` (token →
    sub-agent scope_owner or None) behind one ``threading.Lock``.

    ``take`` is atomic: it returns the full stored tuple for a token and
    removes all associated state, or returns None if the token is absent.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pending: dict[str, tuple[str, dict]] = {}
        self._zone_paths: dict[str, str] = {}
        self._extra_zone_paths: dict[str, tuple[str, ...]] = {}
        self._scope: dict[str, Optional[str]] = {}
        self._log_context: dict[str, dict] = {}
        self._staged_at: dict[str, float] = {}

    def stage(
        self,
        token: str,
        tool_name: str,
        args: dict,
        zone_path: str = "",
        extra_zone_paths: tuple[str, ...] = (),
        scope_owner: Optional[str] = None,
    ) -> None:
        """Atomically stage a pending confirmation and its associated metadata.

        The caller's logging identity (run and ``call_id``/``step``) is captured
        so the deferred call can close with its TOOL_START identity.
        """
        log_context = agent_logging.capture_call_context()
        staged_at = time.perf_counter()
        with self._lock:
            self._pending[token] = (tool_name, args)
            self._log_context[token] = log_context
            self._staged_at[token] = staged_at
            if zone_path:
                self._zone_paths[token] = zone_path
            if extra_zone_paths:
                self._extra_zone_paths[token] = tuple(extra_zone_paths)
            if scope_owner is not None:
                self._scope[token] = scope_owner

    def take(self, token: str) -> Optional[tuple[str, dict]]:
        """Atomically pop the payload and all associated metadata for *token*."""
        with self._lock:
            entry = self._pending.pop(token, None)
            self._log_context.pop(token, None)
            self._staged_at.pop(token, None)
            self._zone_paths.pop(token, None)
            self._extra_zone_paths.pop(token, None)
            self._scope.pop(token, None)
            return entry

    def discard(self, token: str) -> bool:
        """Remove all state for *token* and return True if it existed."""
        with self._lock:
            existed = token in self._pending
            self._pending.pop(token, None)
            self._log_context.pop(token, None)
            self._staged_at.pop(token, None)
            self._zone_paths.pop(token, None)
            self._extra_zone_paths.pop(token, None)
            self._scope.pop(token, None)
            return existed

    def zone_path(self, token: str) -> str:
        """Return the stored zone path for *token*, or ''."""
        with self._lock:
            return self._zone_paths.get(token, "")

    def zone_paths(self, token: str) -> tuple[str, ...]:
        """Return primary and additional authorized paths atomically."""
        with self._lock:
            primary = self._zone_paths.get(token, "")
            return ((primary,) if primary else ()) + self._extra_zone_paths.get(token, ())

    def log_context(self, token: str) -> dict:
        """Return the logging identity captured when *token* was staged."""
        with self._lock:
            return dict(self._log_context.get(token, {}))

    def staged_at(self, token: str) -> Optional[float]:
        """Return the ``time.perf_counter()`` value captured when *token* was staged."""
        with self._lock:
            return self._staged_at.get(token)

    def scope(self, token: str) -> Optional[str]:
        """Return the stored scope_owner for *token*, or None."""
        with self._lock:
            return self._scope.get(token)

    def reset(self) -> None:
        """Clear all staged confirmation state (run-scoped cleanup)."""
        with self._lock:
            self._pending.clear()
            self._log_context.clear()
            self._staged_at.clear()
            self._zone_paths.clear()
            self._extra_zone_paths.clear()
            self._scope.clear()


@dataclass
class _CallContext:
    """Per-call routing context passed to the dispatch-table adapters.

    Carries the optional invocation parameters so each table adapter can forward
    exactly the kwargs its tool accepts today (Decision 3); tools that ignore a
    field simply do not read it.
    """

    caller_depth: int = 0
    caller_tag: str = ""
    chunk_callback: Optional[Callable[[str], None]] = None
    trace_id: str = ""
    # Scheduled execution policy: no operator memory and no interactive approval.
    scheduled: bool = False


# ---------------------------------------------------------------------------
# BuiltinExecutor
# ---------------------------------------------------------------------------

class BuiltinExecutor:
    """
    Executes built-in tools with optional confirmation for dangerous operations.

    Confirmation flow:
      1. execute() detects a dangerous/sensitive operation.
      2. Returns {"requires_confirmation": True, "token": token, "description": desc}.
      3. Caller stores the token and prompts the user.
      4. On user approval:  call confirm(token) → returns the actual result dict.
      5. On user rejection: call cancel(token)  → cleans up state.
    """

    def __init__(
        self,
        agent_cfg: AgentConfig,
        paths: ExecutorPaths,
        *,
        scheduler=None,
        sub_agent_factory=None,
        memory=None,
        working=None,
        results=None,
        notify_html_fn=None,
        context_monitor: Optional["ContextMonitor"] = None,
        path_policy: Optional["PathPolicy"] = None,
    ) -> None:
        """Initialize the built-in tool executor from typed config and runtime paths.

        Args:
            agent_cfg: Typed agent configuration (shell backend, timeouts, limits,
                sub-agent policy, etc.). This is the single source of truth for
                all configurable executor behavior.
            paths: Runtime filesystem paths derived from XDG dirs and session state.
            scheduler: Optional scheduler for the ``schedule`` built-in.
            sub_agent_factory: Callable that constructs a ``SubAgentRunner``.
            memory: Optional ``MemoryStore`` for ``memory_write``.
            working: Optional ``WorkingMemory`` for spawn_agent context summaries.
            results: Optional ``ResultsMemory`` for spawn_agent context summaries.
            notify_html_fn: Optional HTML notification callback.
            context_monitor: Optional shared ``ContextMonitor`` for the
                ``context_profile`` built-in.
            path_policy: Optional frozen :class:`path_policy.PathPolicy`
                constructed at startup (main.py). Required for the nsjail
                backend — mount-table derivation fails closed without it.
                File tools consult it for tier classification (wired in a
                later change step); tests may omit it.
        """
        self._agent_cfg = agent_cfg
        self._paths = paths
        self.scheduler = scheduler  # Optional[Scheduler] — for the schedule built-in
        self._sub_agent_factory = sub_agent_factory  # Callable[[model, context_key, label, notify_fn], SubAgentRunner]
        self._data_dir = paths.data_dir
        self._agent_name = agent_cfg.agent_name
        # XDGPaths.state_home (already agent_name-suffixed) as a str, passed down
        # explicitly so builtin_tools/shell.py doesn't re-derive it independently
        # (single source of truth is xdg.py). Falls back to xdg_paths() when unset
        # (tests, ad-hoc callers).
        self._state_home = paths.state_home or str(xdg_paths(self._agent_name).state_home)
        self._workspace_dir = paths.workspace_dir
        # Optional[str] — current conversation id; set by main.py on startup and
        # rotated by AgentController.reset_task(). Used for per-conversation
        # session_logs paths and persistence.
        self.conversation_id: str = ""
        self._memory = memory  # Optional[MemoryStore] — for memory_write built-in
        self._working = working  # Optional[WorkingMemory] — for spawn_agent context summary
        self._results = results  # Optional[ResultsMemory] — for spawn_agent context summary
        self._max_subagents = agent_cfg.max_subagents
        self._subagent_result_timeout = agent_cfg.subagent_result_timeout
        self._notify_html_fn = notify_html_fn  # Optional[Callable[[str], None]] — HTML notify path
        self._vault_path = paths.vault_path  # Path to TOML vault file for secret_get
        self._log_store_path = paths.log_store_path  # Active SQLite log store for the log_query built-in
        self._vault_secrets: list[str] = list(paths.vault_secrets or [])
        self._secret_registry = paths.secret_registry  # shared masking set (design D2)
        self._vault_snapshot = paths.vault  # boot-time VaultSnapshot for secret_get (D1)
        self._vault_lock = threading.Lock()
        self._graph_memory = None   # Optional[GraphMemoryStore] — set by main.py after init
        self._graph_memory_writer = None  # Optional[GraphMemoryWriter] — set by main.py after init
        # nsjail shell backend state
        self._shell_nsjail_confirm_mode = agent_cfg.shell_nsjail_confirm_mode
        self._shell_nsjail_memory_mb = agent_cfg.shell_nsjail_memory_mb
        self._shell_nsjail_pids_max = agent_cfg.shell_nsjail_pids_max
        self._shell_nsjail_cpu_percent = agent_cfg.shell_nsjail_cpu_percent
        self._allow_net = agent_cfg.allow_net
        self._nsjail_dns_nameserver = agent_cfg.dns_nameserver
        self._shell_nsjail_session_tmpdir = paths.nsjail_session_tmpdir
        self._shell_nsjail_dump_config_on_error = agent_cfg.shell_nsjail_dump_config_on_error
        # Session-scoped env dict for nsjail -E flag injection
        self._shell_env: dict[str, str] = {}
        self._shell_env_lock = threading.Lock()
        # Process-lifetime shell readiness, fixed once by _init_nsjail().
        self._shell_startup_ready = False
        self._shell_unavailable_reason = ""
        # Background sub-agent lifecycle is owned by the supervisor, which also
        # owns the thread pool. The model-facing _exec_spawn_agent shim and the
        # scheduler both delegate accepted runs to it.
        self._supervisor = SubAgentSupervisor(max_subagents=agent_cfg.max_subagents)
        # PendingConfirmations encapsulates staged confirmation state behind one
        # lock. It stores token -> (tool_name, args), plus optional zone_path,
        # zone_tracker and scope_owner for backward-compatible Telegram callbacks.
        self._pending_confirmations = PendingConfirmations()
        # Coordinator reference: set to the ConfirmationManager at run start,
        # set to None at run end (fail-closed for orphaned sub-agents).
        self._coordinator: Optional[ConfirmationManager] = None
        # Active prompt ID and registry reference for sub-agent tracking.
        self._current_prompt_id: Optional[str] = None
        self._prompt_registry: Optional[PromptRegistry] = None
        # Optional prompt callback: fn(token, tool_name, description, caller_tag) -> None
        # Set by main.py after TelegramInterface is created.
        self._subagent_confirm_prompt_fn: Optional[Callable[[str, str, str, str], None]] = None
        # Tool-group handlers own the moved tool bodies; they read late-bound
        # collaborators and stage confirmation via this owner façade at call time.
        self._files = FileTools(self)
        self._memory_tools = MemoryTools(self)
        self._secrets = SecretsTools(self)
        self._logquery = LogQueryTools(self)
        self._shell = ShellTools(self)
        self._shell_env_tools = ShellEnvTools(self)
        self._agents = AgentTools(self)
        # nsjail config builder — instantiated only when startup readiness holds
        self._nsjail_builder: Optional[NsjailConfigBuilder] = None
        # Frozen three-tier path policy (ADR-0026). Must be set before
        # _init_nsjail() so the builder can derive its mount table.
        self.path_policy: Optional["PathPolicy"] = path_policy
        self._init_nsjail()
        # Skill registry — set by main.py after construction.
        self.skill_registry = None  # Optional[SkillRegistry]
        # NOTE: _zone_paths is a compat shim that exposes the internal
        # PendingConfirmations dict for Telegram callbacks. New code should call
        # PendingConfirmations methods or the public executor helpers instead.
        # The lock is held by PendingConfirmations for all mutations.
        # Shared context-window profiler; read by the context_profile built-in tool.
        self._context_monitor: Optional["ContextMonitor"] = context_monitor
        # Name-keyed dispatch registries (replace the former if/elif chains).
        # Each value is a per-tool adapter that forwards exactly the kwargs that
        # tool accepts today (Decision 3); vision_query has no entry — it is
        # executed by the ReAct loop, not by this dispatch.
        self._exec_table = self._build_exec_table()
        # Confirmation-capable execution table: tools whose execute() path may
        # return ``requires_confirmation`` and therefore need a post-approval
        # runner. The two new sub-agent control tools are intentionally absent
        # because they are not confirmation-gated.
        self._run_table = self._build_run_table()

    def _build_exec_table(self) -> dict[str, Callable[[dict, _CallContext], dict]]:
        """Build the execute-path dispatch table for all built-in tools."""
        return {
            "shell": lambda a, ctx: self._shell._exec_shell(
                a, caller_depth=ctx.caller_depth, caller_tag=ctx.caller_tag,
                chunk_callback=ctx.chunk_callback, scheduled=ctx.scheduled,
            ),
            "file_read": lambda a, ctx: self._files._exec_file_read(
                a, caller_depth=ctx.caller_depth, caller_tag=ctx.caller_tag,
                scheduled=ctx.scheduled,
            ),
            "file_write": lambda a, ctx: self._files._exec_file_write(
                a, caller_depth=ctx.caller_depth, caller_tag=ctx.caller_tag,
                scheduled=ctx.scheduled,
            ),
            "file_send": lambda a, ctx: self._files._exec_file_send(
                a, caller_depth=ctx.caller_depth, caller_tag=ctx.caller_tag,
                scheduled=ctx.scheduled,
            ),
            "schedule": lambda a, ctx: self._exec_schedule(a, caller_depth=ctx.caller_depth),
            "spawn_agent": lambda a, ctx: self._exec_spawn_agent(
                a, caller_depth=ctx.caller_depth, caller_tag=ctx.caller_tag,
                trace_id=ctx.trace_id,
            ),
            "get_agent_result": lambda a, ctx: self._exec_get_agent_result(a, caller_tag=ctx.caller_tag),
            "wait_for_any_agent": lambda a, ctx: self._agents._exec_wait_for_any_agent(a, caller_tag=ctx.caller_tag),
            "cancel_agent": lambda a, ctx: self._agents._exec_cancel_agent(a, caller_tag=ctx.caller_tag),
            "memory_write": lambda a, ctx: self._memory_tools._exec_memory_write(
                a, caller_tag=ctx.caller_tag, scheduled=ctx.scheduled,
            ),
            "file_patch": lambda a, ctx: self._files._exec_file_patch(
                a, caller_depth=ctx.caller_depth, caller_tag=ctx.caller_tag,
                scheduled=ctx.scheduled,
            ),
            "file_diff": lambda a, ctx: self._files._exec_file_diff(
                a, caller_depth=ctx.caller_depth, caller_tag=ctx.caller_tag,
                scheduled=ctx.scheduled,
            ),
            "memory_graph_search": lambda a, ctx: self._memory_tools._exec_memory_graph_search(
                a, caller_tag=ctx.caller_tag, scheduled=ctx.scheduled,
            ),
            "memory_graph_store": lambda a, ctx: self._memory_tools._exec_memory_graph_store(
                a, caller_depth=ctx.caller_depth, caller_tag=ctx.caller_tag,
                scheduled=ctx.scheduled,
            ),
            "secret_get": lambda a, ctx: self._secrets._exec_secret_get(
                a, caller_depth=ctx.caller_depth, caller_tag=ctx.caller_tag,
                scheduled=ctx.scheduled,
            ),
            "log_query": lambda a, ctx: self._logquery._exec_log_query(
                a, caller_depth=ctx.caller_depth, caller_tag=ctx.caller_tag,
            ),
            "log_detail": lambda a, ctx: self._logquery._exec_log_detail(
                a, caller_depth=ctx.caller_depth, caller_tag=ctx.caller_tag,
            ),
            "shell_env_set": lambda a, ctx: self._shell_env_tools.shell_env_set(a),
            "shell_env_unset": lambda a, ctx: self._shell_env_tools.shell_env_unset(a),
            "shell_env_list": lambda a, ctx: self._shell_env_tools.shell_env_list(a),
            "shell_env_get": lambda a, ctx: self._shell_env_tools.shell_env_get(a),
            "context_profile": lambda a, ctx: exec_context_profile(self._context_monitor),
            "skill_load": lambda a, ctx: exec_skill_load(a, self.skill_registry),
        }

    def _build_run_table(self) -> dict[str, Callable[[dict, _CallContext], dict]]:
        """Build the confirmation-run dispatch table for dangerous tools."""
        return {
            "shell": lambda a, ctx: self._shell._run_shell(
                a, caller_tag=ctx.caller_tag, chunk_callback=ctx.chunk_callback,
            ),
            "file_read": lambda a, ctx: self._files._run_file_read(a, caller_tag=ctx.caller_tag),
            "file_write": lambda a, ctx: self._files._run_file_write(a, caller_tag=ctx.caller_tag),
            "file_patch": lambda a, ctx: self._files._run_file_patch(a, caller_tag=ctx.caller_tag),
            "file_diff": lambda a, ctx: self._files._run_file_diff(a, caller_tag=ctx.caller_tag),
            "file_send": lambda a, ctx: self._files._run_file_send(a, caller_tag=ctx.caller_tag),
            "memory_graph_store": lambda a, ctx: self._memory_tools._run_memory_graph_store(a, caller_tag=ctx.caller_tag),
            "secret_get": lambda a, ctx: self._secrets._run_secret_get(a, caller_tag=ctx.caller_tag),
            "skill_load": lambda a, ctx: run_full_load(
                str(a.get("id", "")), str(a.get("call_id", "")), self.skill_registry,
                str(a.get(CHECKED_PATH_KEY) or ""), a.get(CHECKED_FILE_KEY),
            ),
        }

    def _init_nsjail(self) -> None:
        """Establish process-lifetime shell readiness; never launches a test jail.

        Readiness requires the ``nsjail`` backend, Linux, ``nsjail`` on PATH,
        existing agent temp and session scratch directories, a frozen
        ``PathPolicy`` and an initialized config builder.  When any is missing,
        shell stays registered but unavailable until the agent is restarted;
        other tools are unaffected.  Requires ``self._allow_net`` and
        ``self._nsjail_dns_nameserver`` to be set before this helper is called.
        """
        reason = self._missing_shell_prerequisite()
        policy = self.path_policy
        if not reason and policy is not None:
            try:
                self._nsjail_builder = NsjailConfigBuilder(
                    session_tmpdir=self._paths.nsjail_session_tmpdir,
                    tmp_dir=self._paths.tmp_dir,
                    path_policy=policy,
                    memory_mb=self._agent_cfg.shell_nsjail_memory_mb,
                    pids_max=self._agent_cfg.shell_nsjail_pids_max,
                    cpu_percent=self._agent_cfg.shell_nsjail_cpu_percent,
                    allow_net=self._allow_net,
                    dns_nameserver=self._nsjail_dns_nameserver,
                )
            except (OSError, ValueError) as exc:
                reason = f"the nsjail config builder could not be initialized ({type(exc).__name__})"
        if reason:
            self._nsjail_builder = None
            self._shell_unavailable_reason = reason
            logger.warning(
                "Built-in shell is unavailable: %s. Other tools remain available. "
                "Restore the prerequisite and restart the agent to enable shell.",
                reason,
            )
            return
        self._shell_startup_ready = True
        logger.info("Built-in shell ready: nsjail isolation prerequisites present")

    def _missing_shell_prerequisite(self) -> str:
        """Return a description of the first missing shell prerequisite, or ``""``."""
        if self._agent_cfg.shell_backend != "nsjail":
            return 'agent.shell_backend must be "nsjail"'
        if not sys.platform.startswith("linux"):
            return f"nsjail isolation requires Linux (host platform is {sys.platform})"
        if shutil.which("nsjail") is None:
            return "the nsjail launcher was not found on PATH"
        for label, path in (
            ("agent temp directory", self._paths.tmp_dir),
            ("session scratch temp directory", self._paths.nsjail_session_tmpdir),
        ):
            if not path or not os.path.isdir(path):
                return f"the {label} is missing ({path or 'unset'})"
        if self.path_policy is None:
            return "no frozen PathPolicy was provided"
        return ""

    @property
    def shell_startup_ready(self) -> bool:
        """Whether shell isolation prerequisites held at startup (fixed for the process)."""
        return self._shell_startup_ready

    @property
    def shell_unavailable_reason(self) -> str:
        """Missing startup prerequisite when shell is unavailable, else ``""``."""
        return self._shell_unavailable_reason

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    @property
    def default_timeout(self) -> int:
        """Default tool timeout in seconds (mirrors ``agent_cfg.tool_timeout``)."""
        return self._agent_cfg.tool_timeout

    @property
    def max_output(self) -> int:
        """Max output size in characters (mirrors ``agent_cfg.max_output_size``)."""
        return self._agent_cfg.max_output_size

    @property
    def _pending(self) -> dict[str, tuple[str, dict]]:
        """Backward-compat read-only view of staged token payloads (token -> (tool, args))."""
        return self._pending_confirmations._pending  # noqa: SLF001

    @property
    def _zone_paths(self) -> dict[str, str]:
        """Backward-compat read-only view of token -> zone_path."""
        return self._pending_confirmations._zone_paths  # noqa: SLF001

    def shutdown(self, graceful_timeout: float = 10.0) -> None:
        """Shut down the sub-agent thread pool.

        Delegates to the supervisor, which signals all active sub-agents to
        cancel, waits up to graceful_timeout seconds for them to finish, then
        forces shutdown of any stragglers.
        """
        self._supervisor.shutdown(graceful_timeout)

    def is_builtin(self, name: str) -> bool:
        return name in BUILTIN_TOOLS

    def all_tools(self) -> list[BuiltinTool]:
        return list(BUILTIN_TOOLS.values())

    def execute(self, tool_name: str, args: Optional[dict] = None, caller_depth: int = 0, caller_tag: str = "",
                chunk_callback: Optional[Callable[[str], None]] = None, trace_id: str = "",
                *, scheduled: bool = False) -> dict:
        """
        Execute a built-in tool. Returns standard result dict, or a
        requires_confirmation dict if the operation needs user approval.

        caller_depth is the depth of the AgentController invoking this tool
        (0 = main agent, 1 = sub-agent). Used to enforce the no-nested-spawn rule.
        caller_tag is a human-readable label for logging (e.g. "[main]", "[sa-fcf85d]").
        chunk_callback is accepted for interface compatibility; the isolated shell
        does not stream chunks and other tools ignore it.
        trace_id is the request-scoped trace of the invoking run; it is propagated to
        spawned sub-agents so their logs correlate with the parent request.
        scheduled marks a scheduled-run dispatch (see :class:`ScheduledToolDispatch`):
        operator memory tools are unavailable and approval is never requested.

        Emits TOOL_START before dispatch and TOOL_END/TOOL_FAILED afterwards
        (TOOL_FAILED on an unexpected exception). These lifecycle events wrap the
        existing dispatch without altering its result-dict contract or exception
        propagation. A deferred result (requires_confirmation) gets no completion
        event — the underlying operation has not run yet. A fresh ``call_id``
        is bound for the whole call, so records emitted inside it carry the id.
        """
        args = args or {}
        marked = tool_name in INTROSPECTION_TOOLS
        tokens = structlog.contextvars.bind_contextvars(introspection=1) if marked else {}
        try:
            return self._execute_in_call_scope(
                tool_name, args, caller_depth, caller_tag, chunk_callback, trace_id, scheduled,
            )
        finally:
            if tokens:
                structlog.contextvars.reset_contextvars(**tokens)

    def _execute_in_call_scope(
        self, tool_name: str, args: dict, caller_depth: int, caller_tag: str,
        chunk_callback: Optional[Callable[[str], None]], trace_id: str, scheduled: bool,
    ) -> dict:
        """Run one call inside its ``call_id`` scope with TOOL_* lifecycle records."""
        with agent_logging.call_scope():
            start = time.perf_counter()
            agent_logging.log_event(
                agent_logging.LogEvent.TOOL_START,
                f"tool start: {tool_name}",
                level=logging.INFO,
                logger=slog,
                tool=tool_name,
                args=self._log_args(tool_name, args),
            )
            try:
                result = self._dispatch(
                    tool_name, args, caller_depth=caller_depth, caller_tag=caller_tag,
                    chunk_callback=chunk_callback, trace_id=trace_id, scheduled=scheduled,
                )
            except Exception as exc:
                dur_ms = int((time.perf_counter() - start) * 1000)
                self._emit_tool_lifecycle_error(tool_name, args, exc, dur_ms)
                raise
            if is_skill_load_pending(result):
                # Deferred skill_load: stage the call's identity (as
                # PendingConfirmations.stage does) so phase 2 can close the
                # still-open span with this call_id/step; TOOL_END is deferred.
                return {
                    **result,
                    "skill_load_log_context": agent_logging.capture_call_context(),
                    "skill_load_t0": start,
                }
            dur_ms = int((time.perf_counter() - start) * 1000)
            self._emit_tool_lifecycle_end(tool_name, args, result, dur_ms)
            return result

    def _log_needles(self) -> tuple[str, ...]:
        """Return the shared masking set's log needles (empty without a registry)."""
        registry = self._secret_registry
        return tuple(registry.log_needles()) if registry is not None else ()

    def _log_args(self, tool_name: str, args: dict) -> str:
        """Return the compact ``args`` summary built from masked arguments.

        Introspection tools log only an argument fingerprint, so their search
        terms never become searchable log data (D10).
        """
        if tool_name in INTROSPECTION_TOOLS:
            return _args_fingerprint(args if isinstance(args, dict) else {})
        return masked_args_repr(tool_name, args if isinstance(args, dict) else {}, self._log_needles())

    def _emit_tool_lifecycle_end(self, tool_name: str, args: dict, result: dict, dur_ms: int) -> None:
        """Emit TOOL_END on a successful result or TOOL_FAILED on an error result.

        A ``requires_confirmation`` result is a deferred operation (nothing has
        executed yet), so no completion event is emitted for it. Result
        payloads are never logged — only ``exit_code``, ``error_type``,
        ``http_status`` (when known) and a never-empty ``err``.
        """
        if isinstance(result, dict) and result.get("requires_confirmation"):
            return
        log_args = self._log_args(tool_name, args)
        if isinstance(result, dict) and result.get("success"):
            agent_logging.log_event(
                agent_logging.LogEvent.TOOL_END,
                f"tool end: {tool_name}",
                level=logging.INFO,
                logger=slog,
                tool=tool_name,
                args=log_args,
                dur_ms=dur_ms,
                exit_code=result.get("exit_code", 0),
                **({"rows": _introspection_rows(tool_name, result)}
                   if tool_name in INTROSPECTION_TOOLS else {}),
            )
            return
        failed = result if isinstance(result, dict) else {"exit_code": -1}
        failure = agent_logging.classify_failure(failed)
        status = {} if failure.http_status is None else {"http_status": failure.http_status}
        agent_logging.log_event(
            agent_logging.LogEvent.TOOL_FAILED,
            f"tool failed: {tool_name}",
            level=logging.ERROR,
            logger=slog,
            tool=tool_name,
            args=log_args,
            dur_ms=dur_ms,
            exit_code=failed.get("exit_code", -1),
            error_type=failure.error_type,
            err=failure_err_text(failed, self._log_needles()),
            **status,
        )

    def _emit_tool_lifecycle_error(
        self, tool_name: str, args: dict, exc: BaseException, dur_ms: int,
    ) -> None:
        """Emit a single TOOL_FAILED for an unexpected exception during a tool run.

        Shared by the ``execute()`` dispatch wrapper and the confirmed-run path
        in ``confirm()`` so a raised (rather than returned-as-dict) failure still
        closes the TOOL_START span. Only TOOL_FAILED is emitted — an additional
        ERROR event would double-count the same failure (see ADR-0023 and the
        react_loop ``_emit_tool_lifecycle`` precedent).
        """
        failure = agent_logging.classify_failure(exc)
        status = {} if failure.http_status is None else {"http_status": failure.http_status}
        agent_logging.log_event(
            agent_logging.LogEvent.TOOL_FAILED,
            f"tool failed: {tool_name}",
            level=logging.ERROR,
            logger=slog,
            tool=tool_name,
            args=self._log_args(tool_name, args),
            dur_ms=dur_ms,
            exit_code=-1,
            error_type=failure.error_type,
            err=failure.message or "exit_code=-1; no error text",
            **status,
        )

    def _dispatch(self, tool_name: str, args: dict, caller_depth: int = 0, caller_tag: str = "",
                  chunk_callback: Optional[Callable[[str], None]] = None, trace_id: str = "",
                  scheduled: bool = False) -> dict:
        """Route a built-in tool call to its handler (no lifecycle logging)."""
        handler = self._exec_table.get(tool_name)
        if handler is None:
            return with_execution(
                {"success": False, "output": "", "error": f"Unknown built-in: {tool_name}", "exit_code": -1},
                "refused",
            )
        ctx = _CallContext(
            caller_depth=caller_depth, caller_tag=caller_tag,
            chunk_callback=chunk_callback, trace_id=trace_id, scheduled=scheduled,
        )
        return handler(args, ctx)

    def resolve_skill_load(self, skill_id: str, call_id: str, *, caller_depth: int = 0,
                           caller_tag: str = "", scheduled: bool = False) -> dict:
        """Authorize and perform a phase-2 FULL skill_load (design D2).

        Authorizes ``realpath(skill_md_path)`` for ``read`` through the same
        gate as ``file_read`` (keyed ``skill_load``, with the realpath as the
        zone so grant buttons apply). Returns the FULL result, a refusal, or a
        ``requires_confirmation`` outcome the caller drives through the shared
        confirmation lifecycle. Lifecycle records are not emitted here.
        """
        registry = self.skill_registry
        skill = registry.get(skill_id) if registry is not None else None
        if skill is None:
            return with_execution(
                {"success": False, "output": "", "error": f"Unknown skill id `{skill_id}`.", "exit_code": -1},
                "refused",
            )
        if self.path_policy is None:
            logger.error("PathPolicy not wired — refusing skill_load")
            return self._files._policy_none_error()
        real = os.path.realpath(skill.skill_md_path)
        # The read (immediate or after confirmation) is bound to this checked path.
        checked_file = file_identity(real)
        args = {"id": skill_id, "call_id": call_id, CHECKED_PATH_KEY: real, CHECKED_FILE_KEY: checked_file}
        gated = self._files._gate(
            real, "read", "skill_load", args, full_load_description(skill_id, os.path.dirname(real)),
            caller_depth=caller_depth, caller_tag=caller_tag, scheduled=scheduled,
        )
        if gated is not None:
            return gated
        return run_full_load(skill_id, call_id, registry, real, checked_file)

    def close_skill_load_span(self, skill_id: str, result: dict, t0: float, *,
                              cancelled: bool = False) -> None:
        """Close a deferred skill_load's TOOL_START span exactly once (design D6).

        The caller restores the dispatch log context first, so the record
        carries the dispatch ``call_id``/``step``. ``dur_ms`` spans deferral
        to close. A cancelled close is the cancelled TOOL_END that ``cancel``
        emits; otherwise TOOL_END on success or TOOL_FAILED on failure.
        """
        args = {"id": skill_id}
        dur_ms = max(0, int((time.perf_counter() - t0) * 1000))
        if not cancelled:
            self._emit_tool_lifecycle_end("skill_load", args, result, dur_ms)
            return
        agent_logging.log_event(
            agent_logging.LogEvent.TOOL_END,
            "tool cancelled: skill_load",
            level=logging.INFO,
            logger=slog,
            tool="skill_load",
            args=self._log_args("skill_load", args),
            dur_ms=dur_ms,
            exit_code=-1,
            cancelled=True,
        )

    def skill_load_reuse_allowed(self, skill_id: str, *, caller_depth: int = 0,
                                 caller_tag: str = "", scheduled: bool = False) -> bool:
        """Non-prompting re-check for a SHORT skill_load answer (design D3).

        True only when a fresh full load would proceed without confirmation:
        the SKILL.md realpath classifies ALLOWED for ``read``, or UNRECOGNISED
        in a non-scheduled run with a covering ``skill_load`` grant. Never
        prompts, stages a token or reads the file.
        """
        registry = self.skill_registry
        skill = registry.get(skill_id) if registry is not None else None
        policy = self.path_policy
        if skill is None or policy is None:
            return False
        real = os.path.realpath(skill.skill_md_path)
        verdict, _reason = policy.classify(real, "read")
        if verdict == PathVerdict.ALLOWED:
            return True
        if verdict == PathVerdict.UNRECOGNISED and not scheduled:
            return self._files._check_grant("skill_load", real, caller_depth, caller_tag)
        return False

    def confirm(self, token: str, chunk_callback: Optional[Callable[[str], None]] = None,
                *, _emit_lifecycle: bool = True,
                on_closed: Optional[Callable[[], None]] = None) -> dict:
        """Execute a previously staged dangerous operation after user confirmation.

        chunk_callback is accepted for interface compatibility only; it is
        ignored because the isolated shell does not stream output.

        execute() deferred the TOOL_END/TOOL_FAILED when it returned
        ``requires_confirmation`` (nothing had run yet), so the confirmed run
        emits the matching completion here — with ``tool`` and ``dur_ms`` — to
        close the TOOL_START span. ``_emit_lifecycle`` is set False by the
        headless bridge, whose own execute() wrapper still owns the span and
        would otherwise double-log the completion. The run and its records
        carry the identity captured at staging (``call_id``, ``step``, run),
        even when confirmation arrives on another thread. ``on_closed`` is
        called right after the completion record was actually emitted (also
        when the run raised); never for an expired token or a suppressed span.
        """
        approved_zone_paths = self._pending_confirmations.zone_paths(token)
        scope_owner = self._pending_confirmations.scope(token)
        log_context = self._pending_confirmations.log_context(token)
        entry = self._pending_confirmations.take(token)
        if entry is None:
            return with_execution(
                {"success": False, "output": "", "error": "Confirmation token expired or unknown.", "exit_code": -1},
                "refused",
            )
        with agent_logging.restore_call_context(log_context):
            return self._run_confirmed(
                entry, token, approved_zone_paths, scope_owner, chunk_callback,
                emit_lifecycle=_emit_lifecycle, on_closed=on_closed,
            )

    def _run_confirmed(self, entry: tuple[str, dict], token: str,
                       approved_zone_paths: tuple[str, ...], scope_owner: Optional[str],
                       chunk_callback: Optional[Callable[[str], None]], *,
                       emit_lifecycle: bool,
                       on_closed: Optional[Callable[[], None]] = None) -> dict:
        """Run a confirmed operation and close its span (see :meth:`confirm`)."""
        tool_name, args = entry
        logger.info("Executing confirmed built-in '%s' (token %s)", tool_name, token[:8])
        start = time.perf_counter()
        try:
            if tool_name == "file_diff":
                result = self._files._run_file_diff(
                    args, approved_zone_paths=approved_zone_paths, scope_owner=scope_owner,
                )
            else:
                result = self._run(tool_name, args, chunk_callback=chunk_callback)
        except Exception as exc:
            if emit_lifecycle:
                dur_ms = int((time.perf_counter() - start) * 1000)
                self._emit_tool_lifecycle_error(tool_name, args, exc, dur_ms)
                if on_closed is not None:
                    on_closed()
            raise
        if emit_lifecycle:
            dur_ms = int((time.perf_counter() - start) * 1000)
            self._emit_tool_lifecycle_end(tool_name, args, result, dur_ms)
            if on_closed is not None:
                on_closed()
        return result

    def cancel(self, token: str, *, on_closed: Optional[Callable[[], None]] = None) -> None:
        """Discard a pending confirmation.

        Closes the TOOL_START span left open when execute() deferred the
        operation: emits a cancelled TOOL_END (``cancelled=True``) when the
        token was still pending, with the identity captured at staging.
        Like other cancelled results it carries ``exit_code = -1``; ``dur_ms``
        spans staging to cancellation. An unknown/expired token is a no-op.
        ``on_closed`` is called only after the cancelled TOOL_END was emitted.
        """
        log_context = self._pending_confirmations.log_context(token)
        staged_at = self._pending_confirmations.staged_at(token)
        entry = self._pending_confirmations.take(token)
        if entry is None:
            return
        tool_name, args = entry
        with agent_logging.restore_call_context(log_context):
            agent_logging.log_event(
                agent_logging.LogEvent.TOOL_END,
                f"tool cancelled: {tool_name}",
                level=logging.INFO,
                logger=slog,
                tool=tool_name,
                args=self._log_args(tool_name, args),
                dur_ms=(
                    max(0, int((time.perf_counter() - staged_at) * 1000))
                    if staged_at is not None else 0
                ),
                exit_code=-1,
                cancelled=True,
            )
        if on_closed is not None:
            on_closed()

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _vault(self) -> VaultSnapshot:
        """Return the boot-time vault snapshot.

        Executors built without one (tests, ad-hoc callers) load ``vault_path``
        once on first use and keep that snapshot; the file is never re-read.

        Raises:
            ConfigError: When the fallback vault file is unreadable or invalid.
        """
        with self._vault_lock:
            if self._vault_snapshot is None:
                self._vault_snapshot = VaultSnapshot.load(self._vault_path)
            return self._vault_snapshot

    def _requires_confirmation(self, tool_name: str, args: dict, description: str,
                               caller_depth: int = 0, caller_tag: str = "",
                               zone_path: str = "", extra_zone_paths: tuple[str, ...] = (),
                               scheduled: bool = False) -> dict:
        # In headless mode (sub-agents, caller_depth >= 1):
        #   shell/dangerous → always deny (too risky to run destructive commands unattended)
        #   file_read/sensitive, file_write, file_patch → require operator confirmation via Telegram
        # Scheduled runs keep the depth-1 shell block, then fail closed for every
        # other approval before any token is staged or prompt is sent.
        scope_owner = self._scope_owner_from_caller_tag(caller_depth, caller_tag)
        if caller_depth >= 1 and tool_name == "shell":
            command = args.get("command", "")
            logger.warning(
                "Headless sub-agent: dangerous shell command blocked (requires confirmation): %s",
                command[:120],
            )
            return with_execution({
                "success": False,
                "output": "",
                "error": (
                    f"Command blocked in headless mode (would require confirmation): {command[:200]}\n"
                    "Tip: use a safer alternative, or break the command into non-destructive steps."
                ),
                "exit_code": -1,
            }, "refused")
        if scheduled:
            logger.info("Scheduled run: '%s' needs operator approval — denied noninteractively", tool_name)
            return scheduled_approval_denied(tool_name)
        if caller_depth >= 1:
            # Non-shell (sensitive file_read, file_write, file_patch): bridge to Telegram
            return self._headless_confirm_bridge(tool_name, args, description, caller_tag=caller_tag,
                                                 zone_path=zone_path, extra_zone_paths=extra_zone_paths)

        token = secrets.token_hex(12)
        self._pending_confirmations.stage(
            token, tool_name, args,
            zone_path=zone_path, extra_zone_paths=extra_zone_paths, scope_owner=scope_owner,
        )
        logger.info("Built-in '%s' requires confirmation, token=%s", tool_name, token[:8])
        return with_execution({
            "requires_confirmation": True,
            "token": token,
            "description": description,
        }, "deferred")

    def _headless_confirm_bridge(self, tool_name: str, args: dict, description: str,
                                 caller_tag: str = "", zone_path: str = "",
                                 extra_zone_paths: tuple[str, ...] = ()) -> dict:
        """Block the sub-agent thread until the operator approves or denies via Telegram.

        If the prompt callback is not wired (bot not ready) or times out, fails closed.
        """
        if self._coordinator is None:
            logger.warning(
                "Headless sub-agent: coordinator unavailable (run ended) — blocking %s (fail-closed)",
                tool_name,
            )
            return with_execution({
                "success": False,
                "output": "",
                "error": (
                    f"Sub-agent sensitive operation blocked: confirmation bridge unavailable "
                    f"(run ended) for '{tool_name}'."
                ),
                "exit_code": -1,
            }, "refused")

        scope_owner = self._scope_owner_from_caller_tag(1, caller_tag)
        if self._subagent_confirm_prompt_fn is None:
            logger.warning(
                "Headless sub-agent: Telegram bridge not wired — blocking %s (fail-closed)",
                tool_name,
            )
            return with_execution({
                "success": False,
                "output": "",
                "error": (
                    f"Sub-agent sensitive operation blocked: Telegram confirmation bridge "
                    f"not available for '{tool_name}'."
                ),
                "exit_code": -1,
            }, "refused")

        token = secrets.token_hex(12)
        self._pending_confirmations.stage(token, tool_name, args, zone_path=zone_path,
                                          extra_zone_paths=extra_zone_paths, scope_owner=scope_owner)

        cancel_event = None
        if scope_owner:
            from sub_agent_registry import get_registry

            record = get_registry().get(scope_owner)
            if record is not None:
                cancel_event = record.cancel_event

        def _cancelled_result() -> dict:
            self._pending_confirmations.discard(token)
            return with_execution({
                "success": False,
                "output": "",
                "error": (
                    f"Sub-agent sensitive operation cancelled before approval "
                    f"('{tool_name}')."
                ),
                "exit_code": -1,
            }, "cancelled")

        if cancel_event is not None and cancel_event.is_set():
            return _cancelled_result()

        logger.info(
            "Headless sub-agent: sending Telegram confirmation prompt for %s (token=%s)",
            tool_name, token[:8],
        )
        try:
            approved = self._coordinator.request_headless_confirmation(
                token, tool_name, description,
                prompt_fn=self._subagent_confirm_prompt_fn,
                caller_tag=caller_tag,
                cancel_event=cancel_event,
            )
        except Exception as exc:
            logger.error(
                "Headless sub-agent: failed to send Telegram prompt for %s: %s — blocking (fail-closed)",
                tool_name, exc,
            )
            self._pending_confirmations.discard(token)
            return with_execution({
                "success": False,
                "output": "",
                "error": f"Sub-agent sensitive operation blocked: could not send Telegram prompt ({exc}).",
                "exit_code": -1,
            }, "refused")

        if cancel_event is not None and cancel_event.is_set():
            return _cancelled_result()

        if not approved:
            self._pending_confirmations.discard(token)
            logger.info("Headless sub-agent: operator denied/timed-out %s (token=%s)", tool_name, token[:8])
            denied = {
                "success": False,
                "output": "",
                "error": (
                    f"Sub-agent sensitive operation denied or timed out "
                    f"('{tool_name}', {self._coordinator.default_headless_timeout}s)."
                ),
                "exit_code": -1,
            }
            if tool_name == "skill_load":
                # Private marker: the loop closes this deferred span as a
                # cancelled TOOL_END (operator denial/timeout) and strips it.
                denied[SKILL_LOAD_DENIED_KEY] = True
            return with_execution(denied, "refused")

        logger.info("Headless sub-agent: operator approved %s (token=%s) — executing", tool_name, token[:8])
        # vision_query is executed by the ReAct loop, not by this executor's
        # run table.  Pop the staged frozen args and hand them back as a
        # re-execute sentinel; the loop will run vision_query itself after the
        # Telegram callback has added the standing grant.
        if tool_name == "vision_query":
            entry = self._pending_confirmations.take(token)
            if entry is None:
                return with_execution({
                    "success": False,
                    "output": "",
                    "error": "vision_query: staged confirmation token expired or unknown.",
                    "exit_code": -1,
                }, "refused")
            return with_execution({
                "vision_reexecute": True,
                "args": entry[1],
                "success": False,
                "output": "",
                "error": "",
            }, "deferred")
        # The enclosing execute() call already owns this tool's lifecycle span,
        # so suppress confirm()'s own completion event to avoid double-logging.
        return self.confirm(token, _emit_lifecycle=False)

    def _run(self, tool_name: str, args: dict, caller_tag: str = "",
             chunk_callback: Optional[Callable[[str], None]] = None) -> dict:
        """Actually execute without any confirmation check."""
        handler = self._run_table.get(tool_name)
        if handler is None:
            return with_execution(
                {"success": False, "output": "", "error": "Unknown built-in", "exit_code": -1},
                "refused",
            )
        ctx = _CallContext(caller_tag=caller_tag, chunk_callback=chunk_callback)
        return handler(args, ctx)

    @staticmethod
    def _scope_owner_from_caller_tag(caller_depth: int, caller_tag: str) -> Optional[str]:
        """Return the sub-agent id for headless confirmation scoping, or None for main.

        Parses the bare agent id from a compound caller_tag (e.g. ``sa-1 r-deadbeef``)
        the same way the auto-approve registry lookup does.
        """
        if caller_depth == 0:
            return None
        if not caller_tag:
            return None
        bare_id = caller_tag.split()[0]
        return bare_id if bare_id else None

    # ---- schedule ----

    def _exec_schedule(self, args: dict, caller_depth: int = 0) -> dict:
        return exec_schedule(self.scheduler, args, caller_depth=caller_depth)

    # ------------------------------------------------------------------
    # spawn_agent
    # ------------------------------------------------------------------

    def _exec_spawn_agent(self, args: dict, caller_depth: int = 0, caller_tag: str = "",
                          trace_id: str = "", options: Optional[SupervisionOptions] = None) -> dict:
        """Façade forwarder for the ``spawn_agent`` tool.

        Kept as a real method with the verbatim signature (Decision 4): several
        tests call it directly and assert on its ``call_args``. The scheduler now
        goes through the public :meth:`spawn_agent` instead. The body lives in
        ``AgentTools``.
        """
        return self._agents._exec_spawn_agent(
            args, caller_depth=caller_depth, caller_tag=caller_tag,
            trace_id=trace_id, options=options,
        )

    def _wire_grant_scope_expiry(self, options: SupervisionOptions) -> None:
        """Wire ``grant_scope_cb`` so the sub-agent's prompt grants expire with its run.

        The callback closes over the depth-0 coordinator's grant ledger captured at
        spawn time (the supervisor's terminal ``finally`` invokes it with the
        sub-agent's agent_id). When no coordinator is wired (headless/test contexts,
        scheduler firing outside a chat run) no grant can ever be created, so no
        callback is needed — fail-closed by construction.
        """
        if options.grant_scope_cb is not None:
            return
        coordinator = self._coordinator
        if coordinator is None:
            return
        ledger = coordinator.grant_ledger

        def _expire_scope(agent_id: str) -> None:
            ledger.clear_prompt_scope(agent_id)

        options.grant_scope_cb = _expire_scope

    def spawn_agent(self, args: dict, options: Optional[SupervisionOptions] = None) -> dict:
        """Public entry point for spawning a sub-agent.

        Delegates to ``_exec_spawn_agent`` with default caller metadata.
        Used by the scheduler to avoid reaching into private methods.
        """
        options = options or SupervisionOptions()
        self._wire_grant_scope_expiry(options)
        return self._exec_spawn_agent(args, options=options)

    def _exec_get_agent_result(self, args: dict, caller_tag: str = "") -> dict:
        """Façade forwarder for the ``get_agent_result`` tool.

        Kept as a real method with the verbatim signature (Decision 4) because
        tests call it directly. The body lives in ``AgentTools``.
        """
        return self._agents._exec_get_agent_result(args, caller_tag=caller_tag)


class ScheduledToolDispatch:
    """Immutable scheduled-origin tool view over a shared :class:`BuiltinExecutor`.

    ``AgentRuntime`` gives each scheduled runner this view instead of the
    shared executor, so every dispatch carries the scheduled execution policy
    explicitly rather than inferring origin from the executor's ambient
    coordinator or prompt ID (isolate-job-execution, design decision 2). Only
    :meth:`execute` differs; every other attribute reads through to the shared
    executor, and the view itself cannot be mutated.
    """

    scheduled = True

    def __init__(self, executor: BuiltinExecutor) -> None:
        object.__setattr__(self, "_executor", executor)

    def __getattr__(self, name: str):
        """Read every non-policy attribute through to the shared executor."""
        return getattr(self._executor, name)

    def __setattr__(self, name: str, value: object) -> None:
        """Reject mutation: the scheduled policy is fixed at construction."""
        raise AttributeError(f"ScheduledToolDispatch is immutable (cannot set {name!r})")

    def execute(self, tool_name: str, args: Optional[dict] = None, caller_depth: int = 0, caller_tag: str = "",
                chunk_callback: Optional[Callable[[str], None]] = None, trace_id: str = "") -> dict:
        """Execute *tool_name* on the shared executor under the scheduled policy."""
        return self._executor.execute(
            tool_name, args, caller_depth=caller_depth, caller_tag=caller_tag,
            chunk_callback=chunk_callback, trace_id=trace_id, scheduled=True,
        )

    def resolve_skill_load(self, skill_id: str, call_id: str, *, caller_depth: int = 0,
                           caller_tag: str = "") -> dict:
        """Run a phase-2 full skill_load on the shared executor under the scheduled policy."""
        return self._executor.resolve_skill_load(
            skill_id, call_id, caller_depth=caller_depth, caller_tag=caller_tag, scheduled=True,
        )

    def skill_load_reuse_allowed(self, skill_id: str, *, caller_depth: int = 0,
                                 caller_tag: str = "") -> bool:
        """Run the skill_load reuse re-check under the scheduled policy (never grant-based)."""
        return self._executor.skill_load_reuse_allowed(
            skill_id, caller_depth=caller_depth, caller_tag=caller_tag, scheduled=True,
        )
