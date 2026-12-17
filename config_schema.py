"""
config_schema.py
----------------
Typed configuration dataclasses with validation.

Usage:
    raw = tomllib.loads(config_text)
    app_config = parse_config(raw)
    # Now use app_config.agent.max_iterations instead of cfg["agent"]["max_iterations"]
"""

from __future__ import annotations

import os
import re
import logging
import copy
import math
from urllib.parse import urlsplit, urlunsplit
from collections.abc import Iterator, Mapping
import dataclasses
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Literal, cast

try:
    import tomli as _tomllib  # type: ignore[import]
except ImportError:
    import tomllib as _tomllib  # type: ignore[no-redef]  # Python 3.11+

from exceptions import ConfigError

if TYPE_CHECKING:
    from vault import VaultSnapshot

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Vault-backed secret loader
# ---------------------------------------------------------------------------

def parse_vault_content(
    content: str, path: str, *, require_all_strings: bool = True
) -> dict:
    """Parse vault file *content* (TOML format) into a ``{key: value}`` dict.

    The vault is a TOML file where every top-level key maps to a string
    secret, for example::

        # ~/.local/state/<agent_name>/secrets.toml
        openai_key = "sk-..."
        bot_token  = "123456:ABC"

    When *require_all_strings* is ``True`` (the default, used for fail-fast
    startup validation) every top-level value must be a string.  Nested
    tables, arrays, integers, booleans, floats, and other non-string types
    are rejected with a :class:`ConfigError` that names the offending key.

    When *require_all_strings* is ``False`` the per-value string check is
    skipped and the parsed table is returned as-is, so a non-string sibling
    key does not break the whole file.  Callers that need a string (e.g. the
    runtime ``secret_get`` tool) must validate the specific key they read.
    TOML-format checks (parse errors, non-table top level) are always
    enforced regardless of this flag.

    Args:
        content: Raw text content of the vault file.
        path: File path used only in error messages.
        require_all_strings: When ``True`` (default), validate that every
            top-level value is a string.  When ``False``, skip that check and
            return the parsed table unmodified.

    Returns:
        A ``dict`` of vault entries.  Values are all ``str`` when
        *require_all_strings* is ``True``; otherwise they may be any TOML type.

    Raises:
        ConfigError: On TOML parse failure, on a non-table top level, or —
            when *require_all_strings* is ``True`` — if any top-level value is
            not a string.
    """
    try:
        data = _tomllib.loads(content)
    except _tomllib.TOMLDecodeError as exc:
        raise ConfigError(
            f"Invalid TOML in vault file at {path!r}: {exc}"
        ) from None

    if not isinstance(data, dict):
        # Defensive: TOML always produces a table at the top level.
        raise ConfigError(f"Vault file at {path!r} is not a TOML table.")
    if require_all_strings:
        for key, value in data.items():
            if not isinstance(value, str):
                raise ConfigError(
                    f"Vault file at {path!r}: value for key '{key}' must be a string, "
                    f"got {type(value).__name__}. All vault values must be strings."
                )
    return data


def _load_vault(path: str) -> dict:
    """Load a TOML vault file into a plain ``{key: value}`` dict.

    The vault is a TOML file where every top-level key maps to a string
    secret.  Non-string values (nested tables, arrays, integers, booleans,
    etc.) are rejected with a :class:`ConfigError` that names the offending
    key.

    Delegates format parsing to :func:`parse_vault_content`.
    """
    try:
        with open(path, encoding="utf-8") as fh:
            content = fh.read()
    except OSError as exc:
        raise ConfigError(f"Cannot read vault file at {path!r}: {exc}") from None
    return parse_vault_content(content, path)


# ---------------------------------------------------------------------------
# Environment-variable and vault-secret expansion
# ---------------------------------------------------------------------------

# Strict variable-name rule: must start with letter/underscore, then alphanumeric.
_ENV_VAR_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_PROVIDER_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")

# Prefixes that mark whole-string references.
_ENV_PREFIX = "env:"
_SEC_PREFIX = "sec:"


def _expand_value(value: Any, path: str = "", vault: Mapping[str, str] | None = None) -> Any:
    """Recursively resolve ``env:VAR`` and ``sec:KEY`` references in raw config values.

    A string value that is **exactly** ``env:VAR`` is replaced with the value
    of environment variable ``VAR``.  A string value that is exactly ``sec:KEY``
    is replaced with the corresponding value from *vault*.

    Any other string is returned unchanged.  Non-string scalars (int, float,
    bool) are always returned unchanged.

    Rules:
    - ``env:VAR`` — whole-string reference; raises :class:`ConfigError` when
      ``VAR`` is not set in the environment.
    - ``sec:KEY`` — whole-string reference; raises :class:`ConfigError` when
      no vault is loaded, when ``KEY`` is missing, or when ``vault`` is not a
      dict.
    - ``env:`` or ``sec:`` with an empty or invalid key raises :class:`ConfigError`.
    - Strings that are not exactly ``env:VAR``/``sec:KEY`` (e.g.
      ``Bearer env:TOKEN``, ``sec:`` at start of longer text, plain values)
      are kept literal.

    The *path* argument is used only in error messages.
    """
    if isinstance(value, str):
        if value.startswith(_ENV_PREFIX):
            var = value[len(_ENV_PREFIX):]
            loc = f" (at {path})" if path else ""
            if not _ENV_VAR_NAME.match(var):
                raise ConfigError(
                    f"empty or invalid variable name in env reference '{value}' in config{loc}: "
                    f"name must match [A-Za-z_][A-Za-z0-9_]*"
                )
            resolved = os.environ.get(var)
            if resolved is None:
                raise ConfigError(
                    f"Environment variable '{var}' referenced in config{loc} is not set. "
                    f"Export it before starting: export {var}=<value>"
                )
            return resolved

        if value.startswith(_SEC_PREFIX):
            key = value[len(_SEC_PREFIX):]
            loc = f" (at {path})" if path else ""
            if vault is None:
                raise ConfigError(
                    f"Vault secret '{value}' referenced in config{loc} but no vault loaded. "
                    f"Set a vault path or add the secret to the config."
                )
            if not _ENV_VAR_NAME.match(key):
                raise ConfigError(
                    f"empty or invalid key name in sec reference '{value}' in config{loc}: "
                    f"name must match [A-Za-z_][A-Za-z0-9_]*"
                )
            if key not in vault:
                raise ConfigError(
                    f"Vault secret key '{key}' referenced in config{loc} is missing. "
                    f"Add it to the vault."
                )
            return vault[key]

        return value

    if isinstance(value, dict):
        return {k: _expand_value(v, path=f"{path}.{k}" if path else k, vault=vault) for k, v in value.items()}

    if isinstance(value, list):
        return [_expand_value(item, path=f"{path}[{i}]", vault=vault) for i, item in enumerate(value)]

    return value


def expand_env(raw: dict, vault: Mapping[str, str] | None = None) -> dict:
    """Resolve all ``env:VAR`` and ``sec:KEY`` references in a raw config dict.

    Returns a new dict where every string value that is exactly ``env:VAR``
    or ``sec:KEY`` has been replaced with the corresponding value.  All other
    values (strings, ints, floats, booleans) are returned unchanged.

    Call this once at load time before passing *raw* to :func:`parse_config`.
    Raises :class:`ConfigError` if any referenced variable or vault key is
    missing, or if the key name is invalid.
    """
    return _expand_value(raw, vault=vault)  # type: ignore[return-value]


# ---------------------------------------------------------------------------
# Vault helpers
# ---------------------------------------------------------------------------

def _has_sec_reference(value: Any) -> bool:
    """Return True if *value* contains any ``sec:`` reference."""
    if isinstance(value, str):
        return value.startswith(_SEC_PREFIX)
    if isinstance(value, dict):
        return any(_has_sec_reference(v) for v in value.values())
    if isinstance(value, list):
        return any(_has_sec_reference(item) for item in value)
    return False


def _expand_path(value: str) -> str:
    """Expand a leading ``~`` (or ``~user``) home-directory reference in *value*.

    Wraps :func:`os.path.expanduser` so every config path field is normalized at
    parse time. Idempotent on paths without a leading tilde. ``~user`` syntax
    is supported via the ``pwd`` module (Unix only).
    """
    return os.path.expanduser(value)


def _parse_bool(value: Any, field_path: str) -> bool:
    """Return *value* as bool, rejecting strings to prevent env refs or
    ``"false"`` from being silently coerced to ``True``."""
    if isinstance(value, bool):
        return value
    raise ConfigError(
        f"Config field '{field_path}' must be a boolean (true/false), "
        f"got {type(value).__name__} {value!r}"
    )


def _parse_int(value: Any, default: int | None, field_path: str) -> int | None:
    """Return *value* as int, falling back to *default* when absent.

    Rejects strings to prevent env-resolved values (e.g. ``"4096"``) from
    silently coercing into numeric fields — env references must only be used
    on string config fields.  When *value* is absent and *default* is ``None``,
    ``None`` is returned.
    """
    if value is None:
        return default
    if isinstance(value, bool):
        raise ConfigError(
            f"Config field '{field_path}' must be an integer, got bool {value!r}"
        )
    if isinstance(value, str):
        raise ConfigError(
            f"Config field '{field_path}' must be an integer, got string {value!r}. "
            f"env:VAR references are only allowed on string config fields."
        )
    try:
        return int(value)
    except (TypeError, ValueError):
        raise ConfigError(
            f"Config field '{field_path}' must be an integer, "
            f"got {type(value).__name__} {value!r}"
        ) from None


def _parse_float(value: Any, default: float, field_path: str) -> float:
    """Return *value* as float, falling back to *default* when absent.

    Rejects strings for the same reason as :func:`_parse_int`.
    """
    if value is None:
        return default
    if isinstance(value, bool):
        raise ConfigError(
            f"Config field '{field_path}' must be a number, got bool {value!r}"
        )
    if isinstance(value, str):
        raise ConfigError(
            f"Config field '{field_path}' must be a number, got string {value!r}. "
            f"env:VAR references are only allowed on string config fields."
        )
    try:
        return float(value)
    except (TypeError, ValueError):
        raise ConfigError(
            f"Config field '{field_path}' must be a number, "
            f"got {type(value).__name__} {value!r}"
        ) from None


def _parse_positive_int(value: Any, default: int, field_path: str) -> int:
    """Return *value* as a strictly positive ``int``; reject bool, float and string.

    Absent (``None``) yields *default*. The error names the key and the accepted shape.
    """
    if value is None:
        return default
    if type(value) is not int or value <= 0:
        # Only integers are echoed; any other value (possibly a resolved secret) is
        # reported by type name alone.
        got = repr(value) if type(value) is int else type(value).__name__
        raise ConfigError(
            f"Config field '{field_path}' must be a positive integer (for example 1024), got {got}"
        )
    return value


def _parse_int_list(value: Any, field_path: str) -> list[int]:
    """Return *value* as a list of ints, rejecting env-resolved string items."""
    if value is None:
        return []
    if not isinstance(value, list):
        raise ConfigError(
            f"Config field '{field_path}' must be a list of integers, "
            f"got {type(value).__name__} {value!r}"
        )
    return [_parse_int(item, 0, f"{field_path}[{i}]") for i, item in enumerate(value)]  # type: ignore[misc]


# ---------------------------------------------------------------------------
# Sub-config dataclasses (all frozen — no accidental mutation)
# ---------------------------------------------------------------------------

# Field metadata declaring a credential: its resolved value joins the masking
# set (see ``iter_secret_values``). A test fails for credential-like field names
# that are neither declared nor allowlisted.
_SECRET_FIELD = MappingProxyType({"secret": True})
# A credential that keeps its unresolved source (literal or whole-string
# ``env:``/``sec:`` reference) after parsing; it is resolved only by the client
# builder, so ``iter_secret_values`` resolves it. Every other credential field
# was already expanded at parse time and is yielded verbatim, never re-resolved.
_DEFERRED_SECRET_FIELD = MappingProxyType({"secret": True, "deferred_reference": True})


@dataclass(frozen=True)
class TelegramConfig:
    bot_token: str = field(repr=False, metadata=_SECRET_FIELD)
    security_mode: str = "allowlist"
    allowed_user_ids: list[int] = field(default_factory=list)
    pairing_timeout: int = 300


@dataclass(frozen=True)
class ModelConfig:
    name: str
    provider: str
    model: str
    api_key: str = field(default="", repr=False, metadata=_SECRET_FIELD)
    base_url: str = ""
    max_tokens: int = 1024
    temperature: float = 0.2
    top_p: float | None = None
    request_timeout: int = 120
    max_retries: int = 5
    retry_delay: int = 2
    vision: bool = False
    reasoning: bool = False
    aliases: list[str] = field(default_factory=list)
    context_window: int | None = None


@dataclass(frozen=True)
class EmbeddingsConfig:
    provider: str = ""
    api_key: str = field(default="", repr=False, metadata=_DEFERRED_SECRET_FIELD)
    model: str = ""
    base_url: str = field(default="", repr=False)
    unavailable_reason: str = ""


@dataclass(frozen=True)
class ProviderConfig:
    """A named provider connection with an unresolved credential source."""

    name: str
    type: Literal["openai", "anthropic", "google", "ollama"]
    api_key: str = field(default="", repr=False, metadata=_DEFERRED_SECRET_FIELD)
    base_url: str = field(default="", repr=False)
    request_timeout: int | float = 120
    # Literal public models.dev catalog ID (never a reference); enrichment only.
    models_dev_provider: str | None = None


@dataclass(frozen=True)
class ResolvedProviderConnection:
    """Runtime-only provider transport and credential for one connection."""

    provider_id: str
    adapter: Literal["openai", "anthropic", "google", "ollama"]
    base_url: str = field(repr=False)
    request_timeout: int | float
    api_key: str = field(repr=False, metadata=_SECRET_FIELD)


@dataclass(frozen=True)
class AgentConfig:
    agent_name: str = "piclaw"
    # DEPRECATED no-op step caps (react loop no longer enforces a step gate):
    # read and discarded at load time so existing config files keep loading
    # without errors. No deprecation warning is emitted.
    max_iterations: int = 8
    scheduled_max_iterations: int = 100
    tool_timeout: int = 10
    max_output_size: int = 4000  # chars: stdout/stderr per-stream limit for shell/tools
    top_tools: int = 3
    # Estimated-input-token threshold for automatic compaction (model-independent):
    # system prompt + chat history/images + complete tool definitions are compared with
    # it, never with model limits.
    compaction_threshold_tokens: int = 60_000
    # INTERNAL, not configurable: ``agent.ctx_max_tokens`` is rejected by
    # ``parse_config`` and no config path populates this attribute. It no longer
    # drives compaction or any live send decision; it remains only for the legacy
    # selection-identity/preview machinery and is deleted with it in task 10.1.
    ctx_max_tokens: int = 90_000
    # Output-token parameter sent only to adapters whose API requires one (Anthropic);
    # never sized from context, discovered limits or the input estimate.
    required_output_cap_tokens: int = 1024
    max_retries: int = 4
    retry_delay: float = 2.0
    max_subagents: int = 6
    subagent_result_timeout: int = 300
    long_run_warn_minutes: int = 30
    default_model: str = ""
    background_model: str = ""
    fallback_models: list[str] = field(default_factory=list)
    # Shell execution backend — only "nsjail" is supported; ``parse_config``
    # rejects any other explicit value (see ``_parse_shell_backend``).
    shell_backend: str = "nsjail"
    shell_pty_cols: int = 220  # terminal width reported to the child (wide → fewer wraps)
    shell_pty_rows: int = 50
    # Stream live shell output to the progress panel in real-time (PTY backend only).
    # When enabled, each chunk of output is forwarded to the UI as it arrives;
    # the panel shows a rolling tail. Requires shell_backend = "pty".
    shell_streaming: bool = False
    # nsjail shell backend — confirmation gate mode when nsjail sandboxing is active.
    # "always" (default): confirm all dangerous patterns (backward-compatible).
    # "adaptive": skip confirmation for "network" category patterns when nsjail
    #   network isolation is active (allow_net = false). All other
    #   categories (including "resource") still require confirmation.
    # "never": skip confirmation for all dangerous patterns when nsjail is active.
    # Falls back to "always" when nsjail is not active (subprocess fallback).
    shell_nsjail_confirm_mode: str = "always"
    # nsjail resource limits — memory cap in MB, max PIDs, CPU percent (1-100)
    shell_nsjail_memory_mb: int = 256
    shell_nsjail_pids_max: int = 64
    shell_nsjail_cpu_percent: int = 50
    # When true, on an nsjail setup failure the generated nsjail config file is
    # copied into the per-conversation session_logs directory for debugging.
    # Off by default to avoid leaving config snapshots on every transient error.
    shell_nsjail_dump_config_on_error: bool = False
    # nsjail network access — when false (default) the jail gets an empty network
    # namespace (clone_newnet: true, no network access); when true the jail shares
    # the host network namespace (clone_newnet: false, network access available).
    allow_net: bool = False
    # Nameserver IP written to /etc/resolv.conf inside the nsjail jail when
    # allow_net is true. The jail has an isolated mount namespace, so the
    # host's resolv.conf is not visible — DNS resolution would fail without
    # this entry. Defaults to Google public DNS (8.8.8.8).
    dns_nameserver: str = "8.8.8.8"
    # Days to retain per-conversation session_logs directories. Folders whose
    # newest file is older than this are deleted at startup, along with the
    # matching conversation JSON file. The active conversation is always kept.
    session_logs_retention_days: int = 7
    # Creativity mode for prompt assembly — default/planner/explorer/resilient
    creativity_mode: str = "default"
    # Steps between fire-and-forget Telegram milestone notifications sent by the
    # main agent (e.g., "step 30 — still running"). 0 disables notifications.
    # Sub-agents never send milestone notifications.
    step_notify_interval: int = 30
    # Minutes of inactivity before a soft "still working?" prompt is injected
    inactivity_warn_minutes: int = 15
    # DEPRECATED no-op (see note at top of class): former plan-execution step cap.
    plan_max_iterations: int = 50


@dataclass(frozen=True)
class GraphMemoryConfig:
    enabled: bool = False
    buffer_pool_mb: int = 256
    extraction_model: str = ""
    extract_every_n_turns: int = 3
    min_message_length: int = 100
    max_context_entries: int = 10
    # Explicit graph extraction route (ADR-0042): nothing is inherited from chat,
    # the catalog, Main or [embeddings]. ``extraction_api_key`` keeps the
    # unresolved value (a literal or a whole-string ``env:``/``sec:`` reference);
    # it is resolved only when the graph extraction client is built.
    extraction_provider: str = ""
    extraction_base_url: str = field(default="", repr=False)
    extraction_api_key: str = field(default="", repr=False, metadata=_DEFERRED_SECRET_FIELD)
    # Sanitized, field-names-only reason; non-empty only for an enabled graph
    # whose extraction settings are unusable (graph memory is then disabled).
    extraction_unavailable_reason: str = ""


@dataclass(frozen=True)
class VaultConfig:
    type: str = "file"


@dataclass(frozen=True)
class SchedulerConfig:
    enabled: bool = True


@dataclass(frozen=True)
class LLMErrorHandlingConfig:
    """Configuration for LLM error recovery (durable checkpoints written for ``/resume``)."""

    checkpoint_enabled: bool = True


@dataclass(frozen=True)
class PathsConfig:
    log_backup_count: int = 30
    prompts_dir: str = "prompts"
    workspace_dir: str = "~/Documents/piclaw_workspace"


@dataclass(frozen=True)
class ExecutorPaths:
    """Runtime filesystem paths for agent execution.

    These paths are derived from XDG directories and session state, not from
    typed configuration values. They are passed as a single bundle so that
    ``AgentController`` and ``SubAgentRunner`` constructors do not need a long
    list of individual path kwargs.

    In addition to the original five path fields, this dataclass now carries
    the XDG-derived runtime paths required by ``BuiltinExecutor`` (e.g. data
    dir, vault path, nsjail session tmpdir). These are runtime/session state,
    not typed config values.
    """

    tmp_dir: str = "/tmp/agent"
    downloads_dir: str = "downloads"
    workspace_dir: str = "~/Documents"
    log_file: str = "agent.log"
    log_backup_count: int = 30
    # Runtime/session paths consumed by BuiltinExecutor.
    data_dir: str = "data"
    state_home: str = ""
    skills_dir: str = ""
    vault_path: str = ""
    log_store_path: str = ""
    nsjail_session_tmpdir: str = ""
    nsjail_agent_dir: str = ""
    # Agent dot-home results dir (~/.<agent>/results) — run-results exchange
    # surface for oversized payloads (see path_policy.py Tier 1).
    results_dir: str = ""
    # vault_secrets is NOT a filesystem path — it is a list of secret key
    # names whose values have been loaded from the vault and whose strings
    # must be redacted from tool output/logs. It lives here alongside paths
    # because BuiltinExecutor receives both path and redaction metadata in a
    # single bundle.
    vault_secrets: list[str] = field(default_factory=list, repr=False, metadata=_SECRET_FIELD)
    # The shared boot-time masking set (secret_masking.SecretRegistry): shell
    # output/artifacts and log_query/log_detail read-time masking use its
    # ``all_needles()``; ``vault_secrets`` is the fallback when it is absent.
    secret_registry: Any = field(default=None, repr=False, compare=False)
    # The boot-time vault snapshot (vault.VaultSnapshot) read by ``secret_get``;
    # when absent, the executor loads ``vault_path`` once on first use.
    vault: Any = field(default=None, repr=False, compare=False)


@dataclass(frozen=True)
class OAuthConfig:
    client_id: str
    client_secret: str = field(repr=False, metadata=_SECRET_FIELD)
    redirect_uri: str
    scope: str
    cert_path: str
    key_path: str
    callback_port: int = 8000
    callback_bind: str = "0.0.0.0"
    # OAuth flow timeout in seconds (consumed by mcp_client.py and
    # mcp_oauth.py via raw dict).
    timeout: int = 300
    # Diagnostic flag: when true, the full authorization URL (containing
    # client_id, scope, state, code_challenge) is logged at INFO. Not for
    # production use. Read at runtime from the raw ``oauth`` dict by
    # ``OAuthProviderFactory.build``; this typed field is for validation only.
    trace: bool = False
    # Provider-specific authorization parameters injected into the auth URL
    # via the SDK's redirect_handler hook.  Used for extensions the MCP SDK
    # does not send itself — e.g. Google requires ``access_type=offline`` and
    # ``prompt=consent`` to return a refresh_token.  Keys are param names,
    # values are param values.  Default: empty dict (no injection).
    extra_auth_params: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class MCPServerConfig:
    name: str
    transport: str  # "stdio" | "http" | "sse"
    command: list[str] = field(default_factory=list)
    url: str = ""
    enabled: bool = True
    timeout: int = 30
    env: dict[str, str] = field(default_factory=dict)
    headers: dict[str, str] = field(default_factory=dict)
    oauth: OAuthConfig | None = None


@dataclass(frozen=True)
class SecurityConfig:
    """Typed ``[security]`` config section — static path-policy lists.

    Paths are validated for type only at parse time; ``~``-expansion and
    realpath resolution happen once at startup in :mod:`path_policy`
    (``PathPolicy.create``). ``prohibited_dirs`` is append-only (config can
    only extend the prohibited set); ``allowed_dirs`` is rw-only (no mode
    syntax exists). Nonexistent entries produce a startup warning from the
    policy constructor, not a config error.
    """

    prohibited_dirs: list[str] = field(default_factory=list)
    allowed_dirs: list[str] = field(default_factory=list)


def _parse_str_list(value: Any, field_path: str) -> list[str]:
    """Return *value* as a list of strings, raising ConfigError otherwise."""
    if value is None:
        return []
    if not isinstance(value, list):
        raise ConfigError(
            f"Config field '{field_path}' must be a list of strings, "
            f"got {type(value).__name__} {value!r}"
        )
    for i, item in enumerate(value):
        if not isinstance(item, str):
            raise ConfigError(
                f"Config field '{field_path}[{i}]' must be a string, "
                f"got {type(item).__name__} {item!r}"
            )
    return list(value)


def _parse_security(raw: dict) -> SecurityConfig:
    """Parse the [security] config section into a SecurityConfig."""
    section = raw.get("security") or {}
    return SecurityConfig(
        prohibited_dirs=_parse_str_list(
            section.get("prohibited_dirs"), "security.prohibited_dirs"
        ),
        allowed_dirs=_parse_str_list(
            section.get("allowed_dirs"), "security.allowed_dirs"
        ),
    )


@dataclass(frozen=True)
class AppConfig:
    """Top-level application configuration — the single source of truth."""
    telegram: TelegramConfig
    agent: AgentConfig
    models: list[ModelConfig]
    embeddings: EmbeddingsConfig
    scheduler: SchedulerConfig
    paths: PathsConfig
    vault: VaultConfig = field(default_factory=VaultConfig)
    graph_memory: GraphMemoryConfig = field(default_factory=GraphMemoryConfig)
    mcp_servers: list[MCPServerConfig] = field(default_factory=list)
    # Chat provider connections, fixed for the process lifetime (ADR-0040):
    # a read-only copy taken at construction; edits take effect after restart.
    providers: Mapping[str, ProviderConfig] = field(default_factory=dict)
    llm_error_handling: LLMErrorHandlingConfig = field(default_factory=LLMErrorHandlingConfig)
    security: SecurityConfig = field(default_factory=SecurityConfig)

    # Keep reference to raw dict for incremental migration — consumers that
    # haven't been updated yet can use this temporarily.
    _raw: dict = field(default_factory=dict, repr=False, compare=False)

    def __post_init__(self) -> None:
        """Freeze the chat connection map into a read-only private copy."""
        object.__setattr__(self, "providers", MappingProxyType(dict(self.providers)))


def _parse_vault(raw: dict) -> VaultConfig:
    """Parse the [vault] config section into a VaultConfig."""
    section = raw.get("vault") or {}
    return VaultConfig(type=section.get("type", "file"))


# ---------------------------------------------------------------------------
# Parser / validator
# ---------------------------------------------------------------------------

def _require(d: dict, key: str, section: str) -> Any:
    """Raise ConfigError if a required key is missing."""
    if key not in d:
        raise ConfigError(f"Missing required config key '{key}' in [{section}]")
    return d[key]


def _parse_telegram(raw: dict) -> TelegramConfig:
    section = raw.get("telegram") or {}

    return TelegramConfig(
        bot_token=_require(section, "bot_token", "telegram"),
        security_mode=section.get("security_mode", "allowlist"),
        allowed_user_ids=_parse_int_list(section.get("allowed_user_ids"), "telegram.allowed_user_ids"),
        pairing_timeout=_parse_int(section.get("pairing_timeout"), 300, "telegram.pairing_timeout"),
    )


def _parse_model(entry: dict, index: int) -> ModelConfig:
    name = entry.get("name") or f"model-{index}"
    provider = entry.get("provider", "")
    if not provider:
        raise ConfigError(f"[[models]] entry '{name}' is missing 'provider'")
    model_id = entry.get("model", "")
    if not model_id:
        raise ConfigError(f"[[models]] entry '{name}' is missing 'model'")
    cfg = ModelConfig(
        name=name,
        provider=provider,
        model=model_id,
        api_key=entry.get("api_key", ""),
        base_url=entry.get("base_url", ""),
        max_tokens=cast(int, _parse_int(entry.get("max_tokens"), 1024, f"models.{name}.max_tokens")),
        temperature=_parse_float(entry.get("temperature"), 0.2, f"models.{name}.temperature"),
        top_p=_parse_float(entry["top_p"], 0.0, f"models.{name}.top_p") if "top_p" in entry else None,
        request_timeout=_parse_int(entry.get("request_timeout"), 120, f"models.{name}.request_timeout"),
        max_retries=_parse_int(entry.get("max_retries"), 5, f"models.{name}.max_retries"),
        retry_delay=_parse_int(entry.get("retry_delay"), 2, f"models.{name}.retry_delay"),
        vision=_parse_bool(entry.get("vision", False), f"models.{name}.vision"),
        reasoning=_parse_bool(entry.get("reasoning", False), f"models.{name}.reasoning"),
        aliases=list(entry.get("aliases") or []),
        context_window=(
            _parse_int(entry.get("context_window"), None, f"models.{name}.context_window")
            if entry.get("context_window") is not None
            else None
        ),
    )
    if cfg.context_window is not None and cfg.context_window <= 0:
        raise ConfigError(
            f"models.{name}.context_window ({cfg.context_window}) must be a positive integer"
        )
    if cfg.context_window is not None and cfg.max_tokens is not None and cfg.context_window <= cfg.max_tokens:
        raise ConfigError(
            f"models.{name}.context_window ({cfg.context_window}) must be greater than "
            f"models.{name}.max_tokens ({cfg.max_tokens})"
        )
    return cfg


def _parse_embeddings(raw: dict, unavailable_reason: str = "") -> EmbeddingsConfig:
    if unavailable_reason:
        return EmbeddingsConfig(unavailable_reason=unavailable_reason)
    section = raw.get("embeddings") or {}
    if not isinstance(section, dict):
        return EmbeddingsConfig()
    def string_value(key: str) -> str:
        value = section.get(key, "")
        return value if isinstance(value, str) else ""
    return EmbeddingsConfig(
        provider=string_value("provider"),
        api_key=string_value("api_key"),
        model=string_value("model"),
        base_url=string_value("base_url"),
        unavailable_reason=unavailable_reason,
    )


_EMBEDDING_FIELDS = ("provider", "base_url", "api_key", "model")


def _resolve_embedding_settings(section: Any) -> tuple[dict[str, Any], str]:
    """Expand non-secret embedding settings without making them startup-fatal.

    All four fields must be explicit, non-blank strings; the reason names the
    offending fields only (never their values) so the operator can fix them.
    """
    if section is None:
        section = {}
    if not isinstance(section, dict):
        return {}, "embeddings must be a table"

    result = dict(section)
    for key in ("provider", "model", "base_url"):
        if key not in section:
            continue
        value = section[key]
        if not isinstance(value, str):
            return result, f"embeddings.{key} must be a string"
        try:
            result[key] = _expand_value(value, path=f"embeddings.{key}")
        except ConfigError:
            result[key] = ""
            return result, f"embeddings.{key} has an unavailable or invalid reference"

    api_key = section.get("api_key", "")
    if not isinstance(api_key, str):
        return result, "embeddings.api_key must be a string credential or reference"

    missing = [
        key for key in _EMBEDDING_FIELDS
        if not isinstance(result.get(key), str) or not result[key].strip()
    ]
    if missing:
        names = ", ".join(f"embeddings.{key}" for key in missing)
        return result, f"{names} must be configured explicitly"
    try:
        _validate_http_url(result["base_url"], "embeddings.base_url")
    except ConfigError:
        return result, "embeddings.base_url must be a valid HTTP(S) URL"
    return result, ""


def _parse_shell_backend(section: dict) -> str:
    """Return the shell backend; omitted means ``"nsjail"``, the only accepted value.

    Raises:
        ConfigError: If ``agent.shell_backend`` is present and is not exactly
            the string ``"nsjail"``.
    """
    if "shell_backend" not in section:
        return "nsjail"
    value = section["shell_backend"]
    if isinstance(value, str) and value == "nsjail":
        return value
    # The rejected value is never echoed: env:/sec: references are resolved
    # before parsing, so it may be a secret.
    raise ConfigError(
        "Config field 'agent.shell_backend' has an unsupported value; the built-in "
        'shell only supports nsjail isolation. Remove the setting or set it to "nsjail".'
    )


def _parse_agent(raw: dict) -> AgentConfig:
    section = raw.get("agent") or {}
    agent_name = section.get("agent_name", "piclaw")
    max_retries = section.get("max_retries", 4)
    if isinstance(max_retries, bool) or not isinstance(max_retries, int) or max_retries < 0:
        raise ConfigError("Config field 'agent.max_retries' must be a nonnegative integer")
    retry_delay = section.get("retry_delay", 2.0)
    if (
        isinstance(retry_delay, bool)
        or not isinstance(retry_delay, (int, float))
        or retry_delay < 0
    ):
        raise ConfigError("Config field 'agent.retry_delay' must be a finite nonnegative number")
    try:
        retry_delay_value = float(retry_delay)
    except (OverflowError, ValueError):
        raise ConfigError("Config field 'agent.retry_delay' must be a finite nonnegative number") from None
    if not math.isfinite(retry_delay_value):
        raise ConfigError("Config field 'agent.retry_delay' must be a finite nonnegative number")
    return AgentConfig(
        agent_name=agent_name,
        max_iterations=_parse_int(section.get("max_iterations"), 8, "agent.max_iterations"),
        scheduled_max_iterations=_parse_int(section.get("scheduled_max_iterations"), 100, "agent.scheduled_max_iterations"),
        tool_timeout=_parse_int(section.get("tool_timeout"), 10, "agent.tool_timeout"),
        max_output_size=_parse_int(section.get("max_output_size"), 4000, "agent.max_output_size"),
        top_tools=_parse_int(section.get("top_tools"), 3, "agent.top_tools"),
        compaction_threshold_tokens=_parse_positive_int(
            section.get("compaction_threshold_tokens"), 60_000, "agent.compaction_threshold_tokens"
        ),
        required_output_cap_tokens=_parse_positive_int(
            section.get("required_output_cap_tokens"), 1024, "agent.required_output_cap_tokens"
        ),
        max_retries=max_retries,
        retry_delay=retry_delay_value,
        max_subagents=_parse_int(section.get("max_subagents"), 6, "agent.max_subagents"),
        subagent_result_timeout=_parse_int(section.get("subagent_result_timeout"), 300, "agent.subagent_result_timeout"),
        long_run_warn_minutes=_parse_int(section.get("long_run_warn_minutes"), 30, "agent.long_run_warn_minutes"),
        default_model="",
        background_model="",
        fallback_models=[],
        shell_backend=_parse_shell_backend(section),
        shell_pty_cols=_parse_int(section.get("shell_pty_cols"), 220, "agent.shell_pty_cols"),
        shell_pty_rows=_parse_int(section.get("shell_pty_rows"), 50, "agent.shell_pty_rows"),
        shell_streaming=_parse_bool(section.get("shell_streaming", False), "agent.shell_streaming"),
        shell_nsjail_confirm_mode=str(section.get("shell_nsjail_confirm_mode", "always")),
        shell_nsjail_memory_mb=_parse_int(section.get("shell_nsjail_memory_mb"), 256, "agent.shell_nsjail_memory_mb"),
        shell_nsjail_pids_max=_parse_int(section.get("shell_nsjail_pids_max"), 64, "agent.shell_nsjail_pids_max"),
        shell_nsjail_cpu_percent=_parse_int(section.get("shell_nsjail_cpu_percent"), 50, "agent.shell_nsjail_cpu_percent"),
        shell_nsjail_dump_config_on_error=_parse_bool(section.get("shell_nsjail_dump_config_on_error", False), "agent.shell_nsjail_dump_config_on_error"),
        allow_net=_parse_bool(section.get("allow_net", False), "agent.allow_net"),
        dns_nameserver=str(section.get("dns_nameserver", "8.8.8.8")),
        session_logs_retention_days=max(1, _parse_int(section.get("session_logs_retention_days"), 7, "agent.session_logs_retention_days")),
        creativity_mode=section.get("creativity_mode", "default"),
        step_notify_interval=_parse_int(section.get("step_notify_interval"), 30, "agent.step_notify_interval"),
        plan_max_iterations=_parse_int(section.get("plan_max_iterations"), 50, "agent.plan_max_iterations"),
        inactivity_warn_minutes=_parse_int(section.get("inactivity_warn_minutes"), 15, "agent.inactivity_warn_minutes"),
    )


def _parse_scheduler(raw: dict) -> SchedulerConfig:
    section = raw.get("scheduler") or {}
    return SchedulerConfig(
        enabled=_parse_bool(section.get("enabled", True), "scheduler.enabled"),
    )


def _parse_llm_error_handling(raw: dict) -> LLMErrorHandlingConfig:
    """Parse the ``[llm_error_handling]`` section."""
    section = raw.get("llm_error_handling", {})
    return LLMErrorHandlingConfig(
        checkpoint_enabled=bool(section.get("checkpoint_enabled", True)),
    )


def _parse_paths(raw: dict, agent_name: str = "piclaw") -> PathsConfig:
    section = raw.get("paths") or {}
    expanded = {
        "log_backup_count": _parse_int(section.get("log_backup_count"), 30, "paths.log_backup_count"),
        "prompts_dir": _expand_path(section.get("prompts_dir", "prompts")),
        "workspace_dir": _expand_path(section.get("workspace_dir", f"~/Documents/{agent_name}_workspace")),
    }
    # Mirror expanded values back into raw so cfg["paths"] and PathsConfig agree.
    if "paths" in raw:
        raw["paths"].update(expanded)
    return PathsConfig(**expanded)


_GRAPH_EXTRACTION_FIELDS = (
    "extraction_provider", "extraction_base_url", "extraction_api_key", "extraction_model",
)


def _resolve_graph_extraction_settings(section: dict[str, Any]) -> tuple[dict[str, str], str]:
    """Validate the four explicit extraction settings of an *enabled* graph.

    Returns ``(values, reason)``. ``reason`` names offending fields only (never
    their values or reference names); the caller degrades graph memory with it
    instead of failing startup. Values are kept verbatim (no stripping). The
    API key stays an unresolved reference: availability is checked when the
    graph extraction client is built.
    """
    values: dict[str, str] = {}
    for key in ("extraction_provider", "extraction_base_url", "extraction_model"):
        value = section.get(key)
        if not isinstance(value, str):
            continue
        try:
            values[key] = _expand_value(value, path=f"graph_memory.{key}")
        except ConfigError:
            return values, f"graph_memory.{key} has an unavailable or invalid reference"
    api_key = section.get("extraction_api_key")
    if isinstance(api_key, str):
        values["extraction_api_key"] = api_key

    missing = [
        key for key in _GRAPH_EXTRACTION_FIELDS
        if not isinstance(values.get(key), str) or not values[key].strip()
    ]
    if missing:
        names = ", ".join(f"graph_memory.{key}" for key in missing)
        return values, f"{names} must be configured explicitly"
    if values["extraction_provider"] not in _PROVIDER_TYPES:
        return values, "graph_memory.extraction_provider must name a supported adapter type"
    try:
        _validate_http_url(values["extraction_base_url"], "graph_memory.extraction_base_url")
    except ConfigError:
        return values, "graph_memory.extraction_base_url must be a valid HTTP(S) URL"
    source = values["extraction_api_key"]
    for prefix in (_ENV_PREFIX, _SEC_PREFIX):
        if source.startswith(prefix) and not _ENV_VAR_NAME.fullmatch(source[len(prefix):]):
            return values, "graph_memory.extraction_api_key has an invalid credential reference"
    return values, ""


def _parse_graph_memory(raw: dict, extraction_source: dict[str, Any] | None = None) -> GraphMemoryConfig:
    section = raw.get("graph_memory") or {}
    enabled = _parse_bool(section.get("enabled", False), "graph_memory.enabled")
    extraction: dict[str, str] = {}
    reason = ""
    source = extraction_source or {}
    if enabled:
        extraction, reason = _resolve_graph_extraction_settings(source)
    else:
        extraction = {k: v for k, v in source.items() if k in _GRAPH_EXTRACTION_FIELDS and isinstance(v, str)}
    return GraphMemoryConfig(
        enabled=enabled,
        buffer_pool_mb=_parse_int(section.get("buffer_pool_mb"), 256, "graph_memory.buffer_pool_mb"),
        extraction_provider=extraction.get("extraction_provider", ""),
        extraction_base_url=extraction.get("extraction_base_url", ""),
        extraction_api_key=extraction.get("extraction_api_key", ""),
        extraction_unavailable_reason=reason,
        extraction_model=extraction.get("extraction_model", ""),
        extract_every_n_turns=_parse_int(section.get("extract_every_n_turns"), 3, "graph_memory.extract_every_n_turns"),
        min_message_length=_parse_int(section.get("min_message_length"), 100, "graph_memory.min_message_length"),
        max_context_entries=_parse_int(section.get("max_context_entries"), 10, "graph_memory.max_context_entries"),
    )


def _parse_oauth(entry: dict, server_name: str) -> OAuthConfig | None:
    """Parse the optional ``oauth`` subsection of an MCP server entry.

    Returns ``None`` when the subsection is absent or empty.  When present,
    ``client_id`` and ``client_secret`` are required.
    """
    oauth = entry.get("oauth")
    if not oauth:
        return None
    if not isinstance(oauth, dict):
        raise ConfigError(
            f"mcp_servers.{server_name}.oauth must be a table, got {type(oauth).__name__}"
        )

    section = f"mcp_servers.{server_name}.oauth"

    # Parse extra_auth_params: a TOML table of string→string mappings.
    raw_extra = oauth.get("extra_auth_params")
    if raw_extra is None:
        extra_auth_params: dict[str, str] = {}
    elif isinstance(raw_extra, dict):
        extra_auth_params = {str(k): str(v) for k, v in raw_extra.items()}
    else:
        raise ConfigError(
            f"{section}.extra_auth_params must be a table, got {type(raw_extra).__name__}"
        )

    return OAuthConfig(
        client_id=_require(oauth, "client_id", section),
        client_secret=_require(oauth, "client_secret", section),
        redirect_uri=_require(oauth, "redirect_uri", section),
        scope=_require(oauth, "scope", section),
        cert_path=_require(oauth, "cert_path", section),
        key_path=_require(oauth, "key_path", section),
        callback_port=_parse_int(
            oauth.get("callback_port"), 8000, f"{section}.callback_port"
        ),
        callback_bind=oauth.get("callback_bind", "0.0.0.0"),
        timeout=_parse_int(oauth.get("timeout"), 300, f"{section}.timeout"),
        trace=_parse_bool(oauth.get("trace", False), f"{section}.trace"),
        extra_auth_params=extra_auth_params,
    )


def _parse_mcp_server(entry: dict, index: int) -> MCPServerConfig:
    name = entry.get("name", "")
    if not name:
        raise ConfigError(f"[[mcp_servers]] entry #{index} is missing 'name'")
    transport = entry.get("transport", "")
    if transport not in ("stdio", "http", "sse"):
        raise ConfigError(
            f"[[mcp_servers]] '{name}': transport must be 'stdio', 'http', or 'sse', got '{transport}'"
        )
    if transport == "stdio" and not entry.get("command"):
        raise ConfigError(f"[[mcp_servers]] '{name}': stdio transport requires 'command' list")
    if transport in ("http", "sse") and not entry.get("url"):
        raise ConfigError(f"[[mcp_servers]] '{name}': {transport} transport requires 'url'")
    oauth = _parse_oauth(entry, name)
    return MCPServerConfig(
        name=name,
        transport=transport,
        command=list(entry.get("command") or []),
        url=entry.get("url", ""),
        enabled=_parse_bool(entry.get("enabled", True), f"mcp_servers.{name}.enabled"),
        timeout=_parse_int(entry.get("timeout"), 30, f"mcp_servers.{name}.timeout"),
        env=dict(entry.get("env") or {}),
        headers=dict(entry.get("headers") or {}),
        oauth=oauth,
    )


def resolve_model_id(selected: str, configured_models: list[dict]) -> str:
    """Resolve a model name/alias to the canonical ``model`` ID.

    The LLM (or a user) may supply the model's ``name`` or a configured
    ``alias`` instead of the full ``model`` identifier
    (e.g. ``kimi-k2.5`` vs ``kimi-k2.5:cloud``).  Resolution order:

    1. Exact match on the ``model`` field — already correct, return as-is.
    2. Case-insensitive match on the ``name`` field.
    3. Case-insensitive match on any entry in the ``aliases`` list.

    Works with both raw ``dict`` entries from the TOML config and with
    :class:`ModelConfig` dataclass instances (accessed via attribute or key).

    Returns the canonical ``model`` ID on success, or ``""`` on failure.
    """
    if not selected:
        return ""

    def _get(m, key: str, default: str = "") -> str:
        if isinstance(m, dict):
            return m.get(key, default) or default
        return getattr(m, key, default) or default

    def _aliases(m) -> list:
        if isinstance(m, dict):
            return m.get("aliases") or []
        return getattr(m, "aliases", None) or []

    selected_lower = selected.lower()
    for m in configured_models:
        if _get(m, "model") == selected:
            return selected
    for m in configured_models:
        if _get(m, "name").lower() == selected_lower:
            return _get(m, "model")
    for m in configured_models:
        for alias in _aliases(m):
            if alias.lower() == selected_lower:
                return _get(m, "model")
    return ""


# ---------------------------------------------------------------------------
# Provider parsing and credential-inheritance helpers
# ---------------------------------------------------------------------------

_PROVIDER_TYPES = ("openai", "anthropic", "google", "ollama")
_PROVIDER_FIELDS = {"type", "api_key", "base_url", "request_timeout", "models_dev_provider"}


def _validate_provider_structure(raw: dict) -> None:
    """Reject legacy model configuration and malformed connection tables early."""
    if "models" in raw:
        raise ConfigError(
            "'models' / [[models]] is no longer supported; configure "
            "[providers.<connection-id>] and select a discovered model with /models"
        )

    providers = raw.get("providers", {})
    if providers is None:
        return
    if not isinstance(providers, dict):
        raise ConfigError("providers must be a table of [providers.<id>] connections")
    for connection_id, entry in providers.items():
        if (
            not isinstance(connection_id, str)
            or not _PROVIDER_ID.fullmatch(connection_id)
        ):
            raise ConfigError(
                "provider connection IDs must match "
                "[A-Za-z0-9][A-Za-z0-9._-]{0,127}"
            )
        if not isinstance(entry, dict):
            raise ConfigError(f"providers.{connection_id} must be a table")
        for key in entry:
            if key not in _PROVIDER_FIELDS:
                if key == "api_key_file":
                    raise ConfigError(
                        f"providers.{connection_id}.api_key_file is unsupported; "
                        f"configure the credential source at providers.{connection_id}.api_key"
                    )
                guidance = (
                    "retries are configured under [agent] max_retries/retry_delay"
                    if key in {"max_retries", "retry_delay", "retries"}
                    else "model selection and generation settings are not connection fields"
                )
                raise ConfigError(
                    f"providers.{connection_id}.{key} is unsupported; a provider connection "
                    "accepts only type, api_key, base_url, request_timeout and models_dev_provider "
                    f"({guidance})"
                )
        adapter = entry.get("type")
        if not isinstance(adapter, str) or adapter not in _PROVIDER_TYPES:
            raise ConfigError(
                f"providers.{connection_id}.type must be one of: "
                f"{', '.join(_PROVIDER_TYPES)}"
            )
        if "api_key" in entry and not isinstance(entry["api_key"], str):
            raise ConfigError(f"providers.{connection_id}.api_key must be a string")
        if "base_url" in entry and not isinstance(entry["base_url"], str):
            raise ConfigError(f"providers.{connection_id}.base_url must be a string")
        if "models_dev_provider" in entry:
            catalog_id = entry["models_dev_provider"]
            if not isinstance(catalog_id, str) or not catalog_id.strip():
                raise ConfigError(
                    f"providers.{connection_id}.models_dev_provider must be a nonempty string"
                )
        timeout = entry.get("request_timeout", 120)
        if (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or not math.isfinite(timeout)
            or timeout <= 0
        ):
            raise ConfigError(
                f"providers.{connection_id}.request_timeout must be a finite positive number"
            )


def _validate_http_url(url: str, field_path: str) -> None:
    """Validate an absolute HTTP(S) URL without exposing parser details."""
    try:
        parsed = urlsplit(url)
        hostname = parsed.hostname
        port = parsed.port
    except ValueError:
        raise ConfigError(f"{field_path} must be a valid HTTP(S) URL") from None
    if parsed.scheme not in {"http", "https"} or not hostname:
        raise ConfigError(f"{field_path} must be a valid HTTP(S) URL")
    if port is not None and not 1 <= port <= 65535:
        raise ConfigError(f"{field_path} must be a valid HTTP(S) URL")


def _parse_providers(raw: dict) -> dict[str, ProviderConfig]:
    """Build ``ProviderConfig`` values from ``[providers.<name>]`` sections.

    Precondition: ``_validate_provider_structure`` already accepted the raw
    structure (container and entry types, connection IDs, allowed fields,
    adapter type, string credential/URL and request timeout). Only
    ``base_url`` has since been expanded, so this performs the checks that
    need the expanded value (URL syntax, cloud Ollama endpoint and credential)
    and applies defaults and endpoint normalization.
    """
    providers_raw = raw.get("providers") or {}
    result: dict[str, ProviderConfig] = {}

    for name, entry in providers_raw.items():
        adapter = entry["type"]
        api_key = entry.get("api_key", "")
        base_url = entry.get("base_url", "")
        if adapter == "ollama":
            if base_url:
                _validate_http_url(base_url, f"providers.{name}.base_url")
                try:
                    parsed = urlsplit(base_url)
                    valid_cloud = (
                        parsed.scheme == "https"
                        and parsed.hostname == "ollama.com"
                        and parsed.port is None
                        and parsed.username is None
                        and parsed.password is None
                        and not parsed.query
                        and not parsed.fragment
                        and parsed.path in {"", "/", "/api", "/api/"}
                    )
                except ValueError:
                    valid_cloud = False
                if not valid_cloud:
                    raise ConfigError(f"providers.{name}.base_url must use the official cloud Ollama origin https://ollama.com (optional /api path only)")
            if not api_key.strip():
                raise ConfigError(f"providers.{name}.api_key is required for cloud Ollama")
            base_url = "https://ollama.com"
        elif base_url:
            _validate_http_url(base_url, f"providers.{name}.base_url")
        timeout_value = entry.get("request_timeout", 120)
        url_parts = urlsplit(base_url)
        result[name] = ProviderConfig(
            name=name,
            type=cast(Any, adapter),
            api_key=api_key,
            base_url=urlunsplit(url_parts._replace(path=url_parts.path.rstrip("/"))),
            request_timeout=cast(int | float, timeout_value),
            models_dev_provider=entry.get("models_dev_provider"),
        )

    return result


def _reject_removed_fields(raw: dict) -> None:
    """Reject legacy removed file-secret fields with clear migration guidance.

    The following fields were removed in favor of vault-backed ``sec:`` references:
    - ``[telegram] bot_token_file``
    - ``[providers.<name>] api_key_file``
    - ``[[models]] api_key_file``
    - ``[embeddings] api_key_file``

    Raises :class:`ConfigError` on the first offending field found.
    """
    _MIGRATION = (
        " Use 'api_key = \"sec:KEY\"' with a vault file instead. "
        "See docs: https://github.com/smallpieclaw/docs/vault"
    )

    telegram = raw.get("telegram") or {}
    if "bot_token_file" in telegram:
        raise ConfigError(
            "[telegram] 'bot_token_file' has been removed. "
            "Use 'bot_token = \"sec:KEY\"' with a vault file instead. "
            "Add your token to the vault and reference it as: bot_token = \"sec:bot_token\""
        )

    providers = raw.get("providers") or {}
    for pname, entry in providers.items():
        if isinstance(entry, dict) and "api_key_file" in entry:
            raise ConfigError(
                f"[providers.{pname}] 'api_key_file' has been removed."
                + _MIGRATION
                + f" Example: api_key = \"sec:{pname}_api_key\""
            )

    embeddings = raw.get("embeddings") or {}
    if isinstance(embeddings, dict) and "api_key_file" in embeddings:
        raise ConfigError(
            "[embeddings] 'api_key_file' has been removed."
            + _MIGRATION
            + " Example: api_key = \"sec:embeddings_api_key\""
        )

    agent = raw.get("agent") or {}
    if "shell_nsjail_network" in agent:
        raise ConfigError(
            "[agent] 'shell_nsjail_network' has been removed. "
            "Replace it with 'allow_net = true' (host network) or "
            "'allow_net = false' (network isolated, the default)."
        )

    paths = raw.get("paths") or {}
    for removed_field in (
        "data_dir", "tool_index_file", "memory_file", "pid_file",
        "downloads_dir", "log_file", "file_vault", "skills_dir",
    ):
        if removed_field in paths:
            raise ConfigError(
                f"[paths] '{removed_field}' has been removed. "
                "Storage paths are now derived from XDG Base Directory env vars "
                "(XDG_CONFIG_HOME, XDG_DATA_HOME, XDG_STATE_HOME, XDG_CACHE_HOME); "
                "only 'workspace_dir' remains configurable in [paths]."
            )

    llm_error_handling = raw.get("llm_error_handling") or {}
    if isinstance(llm_error_handling, dict) and "retry_timeout_seconds" in llm_error_handling:
        raise ConfigError(
            "llm_error_handling.retry_timeout_seconds is no longer supported because "
            "blocking Retry/Cancel cards were removed; remove the key. Failed requests "
            "that could be saved are resumed with /resume."
        )

    graph_memory = raw.get("graph_memory") or {}
    if isinstance(graph_memory, dict) and "db_path" in graph_memory:
        raise ConfigError(
            "[graph_memory] 'db_path' has been removed. "
            "The graph memory database path is now derived from XDG_DATA_HOME."
        )

    agent = raw.get("agent") or {}
    if isinstance(agent, dict):
        for key in ("default_model", "background_model", "fallback_models", "fallback_model"):
            if key in agent:
                raise ConfigError(f"agent.{key} is no longer supported; select a discovered model with /models")
        if "diagnose_empty_responses" in agent:
            raise ConfigError(
                "agent.diagnose_empty_responses is no longer supported; remove the key "
                "(empty-response diagnostics were removed)"
            )
        if "ctx_max_tokens" in agent:
            raise ConfigError(
                "agent.ctx_max_tokens is no longer supported; use agent.compaction_threshold_tokens "
                "(a positive integer of estimated input tokens, default 60000) instead"
            )


def parse_config(
    raw: dict,
    vault_file: str | None = None,
    agent_name: str = "piclaw",
    *,
    vault: VaultSnapshot | None = None,
) -> AppConfig:
    """Parse and validate a raw TOML config dict into a typed AppConfig.

    Environment-variable placeholders (``${VAR}`` and ``${VAR:-default}``) in
    string values are expanded before validation — this is the single place in
    the codebase where config values are resolved against the OS environment.

    *vault* is the boot-time :class:`vault.VaultSnapshot`; ``sec:`` references
    resolve from it by bare key across ``[secrets]`` and ``[values]``.
    *vault_file* remains as an adapter for callers without a snapshot: when
    *vault* is ``None`` it is loaded into a snapshot, and only when *raw*
    contains a ``sec:`` reference. Callers resolve it via
    :func:`xdg.xdg_paths` since the vault location is no longer derived from
    config content.

    Raises ConfigError on missing required fields, invalid values, or
    unset required environment variables.
    """
    raw = copy.deepcopy(raw)
    _validate_provider_structure(raw)
    _reject_removed_fields(raw)

    # Keep provider and embedding sections out of global expansion/vault scans:
    # their credentials resolve only at their matching runtime client, and
    # invalid embedding settings degrade indexing rather than blocking chat.
    provider_source = raw.pop("providers", {})
    embedding_present = "embeddings" in raw
    embedding_source = raw.pop("embeddings", None)
    # Graph extraction settings are validated and degraded on their own, so an
    # unresolved reference there never aborts startup (nor is a vault required).
    graph_extraction_source: dict[str, Any] = {}
    graph_section = raw.get("graph_memory")
    if isinstance(graph_section, dict):
        for key in _GRAPH_EXTRACTION_FIELDS:
            if key in graph_section:
                graph_extraction_source[key] = graph_section.pop(key)

    vault_values: Mapping[str, str] | None = None
    if _has_sec_reference(raw):
        if vault is None and not vault_file:
            raise ConfigError(
                "Config contains a 'sec:' reference but no vault file was provided."
            )
        vault_values = _vault_snapshot(vault, vault_file).as_mapping()

    # Expand ${VAR} / ${VAR:-default} placeholders and sec: secrets before any other processing.
    raw = expand_env(raw, vault=vault_values)

    provider_values: dict[str, dict[str, Any]] = {}
    if isinstance(provider_source, dict):
        for connection_id, source in provider_source.items():
            entry = dict(source)
            if "base_url" in entry:
                try:
                    entry["base_url"] = _expand_value(
                        entry["base_url"], path=f"providers.{connection_id}.base_url"
                    )
                except ConfigError:
                    raise ConfigError(
                        f"providers.{connection_id}.base_url has an unavailable or invalid reference"
                    ) from None
            provider_values[connection_id] = entry
    if "providers" in raw or provider_values:
        raw["providers"] = provider_values

    embedding_values, embedding_reason = _resolve_embedding_settings(embedding_source)
    if embedding_present:
        raw["embeddings"] = embedding_values

    providers = _parse_providers(raw)
    embeddings_config = _parse_embeddings(raw, embedding_reason)
    if (
        not embeddings_config.unavailable_reason
        and embeddings_config.provider not in _PROVIDER_TYPES
    ):
        embeddings_config = EmbeddingsConfig(
            unavailable_reason="embeddings.provider must name a supported adapter type"
        )
    models: list[ModelConfig] = []

    mcp_raw = raw.get("mcp_servers") or []
    mcp_servers = [_parse_mcp_server(s, i) for i, s in enumerate(mcp_raw)]

    return AppConfig(
        telegram=_parse_telegram(raw),
        agent=_parse_agent(raw),
        models=models,
        embeddings=embeddings_config,
        scheduler=_parse_scheduler(raw),
        paths=_parse_paths(raw, agent_name=agent_name),
        vault=_parse_vault(raw),
        graph_memory=_parse_graph_memory(raw, graph_extraction_source),
        mcp_servers=mcp_servers,
        providers=providers,
        llm_error_handling=_parse_llm_error_handling(raw),
        security=_parse_security(raw),
        _raw=raw,
    )


def iter_secret_values(
    app_cfg: AppConfig, *, vault: VaultSnapshot | None = None,
) -> Iterator[str]:
    """Yield the resolved value of every config field declared as a credential.

    Walks *app_cfg* (nested dataclasses, lists and mappings). Only fields
    declared deferred (``_DEFERRED_SECRET_FIELD``: provider, embeddings and
    graph extraction keys) still hold their source, so there ``env:VAR``
    resolves from the environment and ``sec:KEY`` from *vault*; an unresolved
    reference yields nothing (the runtime resolver reports it). Every other
    credential was expanded at parse time and is yielded verbatim, even when
    its value happens to look like a reference.
    """
    yield from _walk_secret_values(app_cfg, vault)


def _walk_secret_values(node: Any, vault: VaultSnapshot | None) -> Iterator[str]:
    """Recursive helper for :func:`iter_secret_values`."""
    if dataclasses.is_dataclass(node) and not isinstance(node, type):
        for f in dataclasses.fields(node):
            value = getattr(node, f.name)
            if f.metadata.get("secret"):
                deferred = bool(f.metadata.get("deferred_reference"))
                values = value if isinstance(value, (list, tuple)) else [value]
                for item in values:
                    if not isinstance(item, str):
                        continue
                    resolved = _resolve_secret_reference(item, vault) if deferred else item
                    if resolved:
                        yield resolved
            else:
                yield from _walk_secret_values(value, vault)
    elif isinstance(node, Mapping):
        for value in node.values():
            yield from _walk_secret_values(value, vault)
    elif isinstance(node, (list, tuple)):
        for value in node:
            yield from _walk_secret_values(value, vault)


def _resolve_secret_reference(value: Any, vault: VaultSnapshot | None) -> str:
    """Resolve an ``env:``/``sec:`` reference (or literal) to its value; ``""`` if unknown."""
    if not isinstance(value, str):
        return ""
    if value.startswith("env:"):
        return os.environ.get(value[4:], "")
    if value.startswith("sec:"):
        entry = vault.get(value[4:]) if vault is not None else None
        return entry.value if entry is not None else ""
    return value


def _vault_snapshot(vault: VaultSnapshot | None, vault_file: str | None) -> VaultSnapshot:
    """Return *vault*, or load *vault_file* into a snapshot (``vault_file`` adapter)."""
    if vault is not None:
        return vault
    from vault import VaultSnapshot  # noqa: PLC0415 — vault imports config_schema

    if not vault_file:
        return VaultSnapshot.empty()
    return VaultSnapshot.load(vault_file)


def resolve_provider_connection(
    connection: ProviderConfig,
    *,
    vault_file: str | None = None,
    vault: VaultSnapshot | None = None,
) -> ResolvedProviderConnection:
    """Resolve one connection's credential for its matching provider client.

    ``sec:`` credentials come from the boot-time *vault* snapshot; *vault_file*
    is the adapter for callers without one. Errors intentionally identify only
    the configuration field, never its credential source or value.
    """
    source = connection.api_key
    api_key = source
    if source.startswith("env:"):
        variable = source[4:]
        if not _ENV_VAR_NAME.fullmatch(variable):
            raise ConfigError(f"providers.{connection.name}.api_key has an invalid credential reference")
        api_key = os.environ.get(variable, "")
        if not api_key:
            raise ConfigError(f"providers.{connection.name}.api_key credential is unavailable")
    elif source.startswith("sec:"):
        key = source[4:]
        if (vault is None and not vault_file) or not _ENV_VAR_NAME.fullmatch(key):
            raise ConfigError(f"providers.{connection.name}.api_key credential is unavailable")
        try:
            entry = _vault_snapshot(vault, vault_file).get(key)
        except ConfigError:
            raise ConfigError(f"providers.{connection.name}.api_key credential is unavailable") from None
        resolved = entry.value if entry is not None else ""
        if not resolved:
            raise ConfigError(f"providers.{connection.name}.api_key credential is unavailable")
        api_key = resolved
    if connection.type == "ollama" and not api_key:
        raise ConfigError(f"providers.{connection.name}.api_key is required for cloud Ollama")
    return ResolvedProviderConnection(
        provider_id=connection.name,
        adapter=connection.type,
        base_url=connection.base_url,
        request_timeout=connection.request_timeout,
        api_key=api_key,
    )
