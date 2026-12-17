"""
agent_logging.py
----------------
structlog-based structured-primary logging for the agent.

Provides a dual-sink logging setup: a primary machine-readable SQLite sink
(``agent_logs.sqlite``) and a secondary human prose sink (``agent.log`` + stdout),
both rendered from one structlog processor chain so their content cannot drift.

Run identity — the trace id (``r-<hex>``), agent label, and source tag — is
carried via ``structlog.contextvars`` and merged into every event as structured
fields (observability-only ambient state; correctness-critical trace
propagation remains explicit elsewhere). A closed :class:`LogEvent` taxonomy
gives the agent a stable, enumerable vocabulary for runtime log introspection
(see the ``log_query`` built-in tool). Known secret values are redacted from all
fields before either sink serializes.

Integration with stdlib ``logging`` is via ``structlog.stdlib.ProcessorFormatter``:
existing ``logging.getLogger(__name__)`` call sites keep working (their records
flow through ``foreign_pre_chain``), while hot-set call sites use
``structlog.get_logger()`` with structured key-values.
"""

from __future__ import annotations

import contextlib
import dataclasses
import enum
import gzip
import itertools
import json
import logging
import logging.handlers
import os
import re
import secrets
import shutil
import sys
import threading
import time
import uuid
from typing import Any, Iterable, Iterator, Mapping, cast

import sqlite_log
from secret_masking import SecretRegistry
from builtin_tools.text_utils import build_redaction_needles, redact_with_needles

import structlog
from structlog.typing import EventDict, WrappedLogger

_REDACTION_PLACEHOLDER = "***REDACTED***"


# ---------------------------------------------------------------------------
# Closed event taxonomy
# ---------------------------------------------------------------------------
class LogEvent(str, enum.Enum):
    """Closed, enumerable set of structured lifecycle event types.

    Emitted under the ``event_type`` key (structlog reserves ``event`` for the
    human message); these records land in ``agent.jsonl`` (primary) and
    ``agent.log`` (prose). Core lifecycle members are emitted by the react loop
    and its direct collaborators (llm_client, builtin_executor). Plain
    ``logger.`` records from other modules flow through the shared processor
    chain without an ``event_type`` field. Optional background components emit
    diagnostics to their own component logs, not the primary sinks, and never
    extend this enum.
    """

    TOOL_START = "TOOL_START"
    TOOL_END = "TOOL_END"
    TOOL_FAILED = "TOOL_FAILED"
    LLM_CALL = "LLM_CALL"
    LLM_END = "LLM_END"
    LLM_FAILED = "LLM_FAILED"
    STEP_BEGIN = "STEP_BEGIN"
    STEP_END = "STEP_END"
    RUN_BEGIN = "RUN_BEGIN"
    RUN_END = "RUN_END"
    BOOT_BEGIN = "BOOT_BEGIN"
    BOOT_END = "BOOT_END"
    ERROR = "ERROR"  # reserved, zero emitters — kept for future error paths (ADR-0023)

    def __str__(self) -> str:  # so f-strings / str() yield the bare value
        return self.value


# ---------------------------------------------------------------------------
# Secret redaction processor (Option A: exact vault-value match)
# ---------------------------------------------------------------------------
# Generated identity, classification and measure fields: produced by our code
# from controlled values, never masked (design D3).
NEVER_MASKED_KEYS = frozenset({
    "ts", "level", "logger", "agent", "trace", "prompt_id", "event_type", "boot_id", "pid",
    "call_id", "parent_call_id", "step", "tool", "server", "model", "provider", "error_type",
    "outcome", "introspection", "dur_ms", "exit_code", "http_status", "tokens_in", "tokens_out",
    "job", "job_run_id",
})


def redact_free_text(registry: SecretRegistry):
    """Return a structlog processor masking the registry's log needles in free text.

    Every field except :data:`NEVER_MASKED_KEYS` is masked (nested dict keys
    and values included) with literal and JSON-escaped needle forms. Needles
    are read from *registry* on each record, so secrets registered at run time
    are masked from then on. Values shorter than six characters are not
    needles (``SecretRegistry.log_needles``).
    """

    def redact(_logger: WrappedLogger, _name: str, event_dict: EventDict) -> EventDict:
        needles = build_redaction_needles(registry.log_needles())
        if not needles:
            return event_dict
        for key, value in list(event_dict.items()):
            if key not in NEVER_MASKED_KEYS:
                event_dict[key] = redact_with_needles(value, needles, _REDACTION_PLACEHOLDER)
        return event_dict

    return redact


# Caps applied after masking so truncation never splits an unmasked secret
# (design D3). ``err`` matches log_detail's full-fidelity bound (ADR-0032).
_FREE_TEXT_CAPS = {"msg": 8_000, "args": 8_000, "goal": 8_000, "err": 65_536}


def cap_free_text(_logger: WrappedLogger, _name: str, event_dict: EventDict) -> EventDict:
    """Cap ``msg``/``args``/``goal`` at 8,000 and ``err`` at 65,536 characters.

    A capped value ends with ``…[+N chars]`` naming how many were removed.
    """
    for key, limit in _FREE_TEXT_CAPS.items():
        value = event_dict.get(key)
        if isinstance(value, str) and len(value) > limit:
            event_dict[key] = f"{value[:limit]}…[+{len(value) - limit} chars]"
    return event_dict


# ---------------------------------------------------------------------------
# Human prose renderer — reproduces "[label trace] message key=value"
# ---------------------------------------------------------------------------
class _ProseRenderer:
    """Render an event dict as the legacy human line, preserving grep habits.

    Shape: ``<ts> [<LEVEL>] <logger>: [<label> <trace>] <message> k=v ...`` —
    matching the previous ``%(asctime)s [%(levelname)s] %(name)s: %(message)s``
    format with the run-identity prefix restored from structured fields.
    """

    def __call__(self, _logger: WrappedLogger, _name: str, event_dict: EventDict) -> str:
        ts = event_dict.pop("ts", "")
        level = str(event_dict.pop("level", "")).upper()
        logger_name = event_dict.pop("logger", "")
        message = event_dict.pop("msg", event_dict.pop("event", ""))
        agent = event_dict.pop("agent", "")
        trace = event_dict.pop("trace", "")
        # Process identity is for the structured store; prose lines keep their format.
        event_dict.pop("boot_id", None)
        event_dict.pop("pid", None)

        ident = " ".join(part for part in (agent, trace) if part)
        prefix = f"[{ident}] " if ident else ""
        extras = " ".join(f"{k}={v}" for k, v in event_dict.items())

        line = f"{ts} [{level}] {logger_name}: {prefix}{message}"
        if extras:
            line = f"{line} {extras}"
        return line


# ---------------------------------------------------------------------------
# Rotation — daily, date-suffixed, gzip-compressed backups
# ---------------------------------------------------------------------------
def _gzip_rotator(source: str, dest: str) -> None:
    """Compress the rotated file to ``<dest>.gz`` and remove the plain source."""
    with open(source, "rb") as sf, gzip.open(f"{dest}.gz", "wb") as df:
        shutil.copyfileobj(sf, df)
    try:
        os.remove(source)
    except OSError:
        pass


class _GzipTimedRotatingFileHandler(logging.handlers.TimedRotatingFileHandler):
    """Daily rotation with Linux-style date suffixes and gzip compression.

    Rotated files look like ``agent.log.2026-07-05.gz``. ``extMatch`` is widened
    so the handler's retention pruning still recognizes gzipped backups and
    honors ``backupCount``.
    """

    def __init__(self, filename: str, *, backup_count: int = 30) -> None:
        super().__init__(
            filename,
            when="midnight",
            interval=1,
            backupCount=backup_count,
            encoding="utf-8",
            utc=False,
        )
        self.rotator = _gzip_rotator
        # Default midnight extMatch is r"^\d{4}-\d{2}-\d{2}(\.\w+)?$"; allow a
        # trailing ".gz" so getFilesToDelete() prunes compressed backups too.
        self.extMatch = re.compile(r"^\d{4}-\d{2}-\d{2}(\.\w+)?(\.gz)?$", re.ASCII)


# ---------------------------------------------------------------------------
# Shared processor chain
# ---------------------------------------------------------------------------
def _shared_processors(registry: SecretRegistry | frozenset[str]) -> list:
    """Build the processor chain shared by native and foreign records.

    Order: contextvars identity → process identity (``boot_id``/``pid``) →
    level → logger name → ISO timestamp → stdlib ``extra=`` fields →
    rename ``event``→``msg`` → redact secrets → bound marked scheduled-selector
    warnings. Renderers run afterwards, per handler.
    """
    return [
        structlog.contextvars.merge_contextvars,
        add_boot_fields,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        structlog.processors.TimeStamper(fmt="iso", key="ts"),
        structlog.stdlib.ExtraAdder(),
        structlog.processors.EventRenamer("msg"),
        redact_free_text(
            registry if isinstance(registry, SecretRegistry) else SecretRegistry(registry)
        ),
        cap_free_text,
        _bound_scheduled_selector_warning,
    ]


# Process identity set once per ``setup_logging`` (design D4). A processor, not
# contextvars, injects it so records from unbound worker threads carry it too.
_boot_fields: dict[str, Any] = {}


def add_boot_fields(_logger: WrappedLogger, _name: str, event_dict: EventDict) -> EventDict:
    """Add the process-constant ``boot_id`` and ``pid`` once logging is set up."""
    for key, value in _boot_fields.items():
        event_dict.setdefault(key, value)
    return event_dict


_SCHEDULED_SELECTOR_MARKER = "scheduled_selector_warning"
_SCHEDULED_SELECTOR_MAX_MSG = 256
_TRUNCATION_INDICATOR = "..."


def _bound_scheduled_selector_warning(
    _logger: WrappedLogger, _name: str, event_dict: EventDict
) -> EventDict:
    """Cap the already-redacted ``msg`` of marked stdlib records at 256 chars.

    Only records whose ``LogRecord`` carries ``scheduled_selector_warning is
    True`` (set via ``extra=``) are bounded; every other record is untouched.
    Must run after the redactor so truncation never exposes a secret fragment.
    """
    # ExtraAdder copies the internal marker into the event dict; it is consumed
    # here and never reaches a sink.
    event_dict.pop(_SCHEDULED_SELECTOR_MARKER, None)
    record = event_dict.get("_record")
    if getattr(record, _SCHEDULED_SELECTOR_MARKER, False) is not True:
        return event_dict
    message = event_dict.get("msg")
    if isinstance(message, str) and len(message) > _SCHEDULED_SELECTOR_MAX_MSG:
        keep = _SCHEDULED_SELECTOR_MAX_MSG - len(_TRUNCATION_INDICATOR)
        event_dict["msg"] = message[:keep] + _TRUNCATION_INDICATOR
    return event_dict


# ---------------------------------------------------------------------------
# Public setup
# ---------------------------------------------------------------------------
def setup_bootstrap() -> None:
    """Minimal stdout-only prose logging before config (and the XDG path) load."""
    shared = _shared_processors(frozenset())
    structlog.configure(
        processors=shared + [structlog.stdlib.ProcessorFormatter.wrap_for_formatter],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=False,
    )
    formatter = structlog.stdlib.ProcessorFormatter(
        foreign_pre_chain=shared,
        processors=cast(Any, [structlog.stdlib.ProcessorFormatter.remove_processors_meta, _ProseRenderer()]),
    )
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(formatter)
    root = logging.getLogger()
    _reset_handlers(root)
    root.setLevel(logging.INFO)
    root.addHandler(handler)


def setup_logging(
    log_file: str,
    *,
    db_path: str | None = None,
    graph_memory_log: str | None = None,
    backup_count: int = 30,
    secret_values: Iterable[str] = (),
    registry: SecretRegistry | None = None,
    stream=None,
) -> str:
    """Configure structlog dual-sink logging and return the SQLite store path.

    Args:
        log_file: Resolved absolute prose log path (``XDGPaths.log_file``).
        db_path: Resolved absolute SQLite store path (``XDGPaths.log_store``).
            Defaults to ``<log_file dir>/agent_logs.sqlite`` when omitted.
        graph_memory_log: Dedicated component log path for the optional
            graph-memory component. Defaults to ``<log_file dir>/graph_memory.log``.
        backup_count: Number of daily rotated backups to retain per sink.
        secret_values: Adapter for callers without a registry: known secret
            strings, used only when *registry* is omitted.
        registry: The boot-time :class:`SecretRegistry`; its log needles are
            masked in free-text fields, including secrets registered later.
        stream: Console stream for the prose sink (defaults to ``sys.stdout``).

    Returns:
        The path to the primary SQLite structured-log sink.
    """
    if stream is None:
        stream = sys.stdout
    log_dir = os.path.dirname(os.path.abspath(log_file))
    os.makedirs(log_dir, exist_ok=True)
    if db_path is None:
        db_path = os.path.join(log_dir, sqlite_log.DEFAULT_STORE_FILENAME)
    if graph_memory_log is None:
        graph_memory_log = os.path.join(log_dir, "graph_memory.log")
    if registry is None:
        registry = SecretRegistry(secret_values)
    # A new process identity per configuration (design D4).
    _boot_fields.clear()
    _boot_fields.update(boot_id=uuid.uuid4().hex, pid=os.getpid())

    shared = _shared_processors(registry)
    structlog.configure(
        processors=shared + [structlog.stdlib.ProcessorFormatter.wrap_for_formatter],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=False,
    )

    structured_formatter = structlog.stdlib.ProcessorFormatter(
        foreign_pre_chain=shared,
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            structlog.processors.JSONRenderer(),
        ],
    )
    prose_formatter = structlog.stdlib.ProcessorFormatter(
        foreign_pre_chain=shared,
        processors=cast(
            Any,
            [structlog.stdlib.ProcessorFormatter.remove_processors_meta, _ProseRenderer()],
        ),
    )

    def _configure_isolated_logger(
        name: str,
        log_path: str,
        prose_formatter: logging.Formatter,
        *,
        stream,
        backup_count: int,
        logger_level: int = logging.INFO,
        console_level: int = logging.WARNING,
    ) -> logging.Logger:
        """Configure an isolated component logger with its own file + console handlers.

        Removes and closes any existing handlers before wiring the new ones to
        make reconfiguration idempotent. The file handler uses the shared gzip
        rotator; console visibility is gated by *console_level*.
        """
        component_logger = logging.getLogger(name)
        component_logger.propagate = False
        component_logger.setLevel(logger_level)
        for handler in component_logger.handlers[:]:
            component_logger.removeHandler(handler)
            try:
                handler.close()
            except OSError:
                pass
        file_handler = _GzipTimedRotatingFileHandler(log_path, backup_count=backup_count)
        file_handler.setFormatter(prose_formatter)
        console_handler = logging.StreamHandler(stream)
        console_handler.setFormatter(prose_formatter)
        console_handler.setLevel(console_level)
        component_logger.addHandler(file_handler)
        component_logger.addHandler(console_handler)
        return component_logger

    # Writer-warning log isolation: must be wired BEFORE writer.start() so the
    # writer thread's startup-failure warning lands in agent.log rather than
    # lastResort stderr. propagate=False prevents overflow/disable warnings from
    # re-entering SQLiteQueueHandler.emit() on the same call stack (ADR-0025).
    #
    # Known footgun (ora-2): this logger attaches its own rotating handler to
    # ``agent.log`` while the root logger's prose_handler also rotates the same
    # file (two independent TimedRotatingFileHandler instances on one file ==
    # rotation-race risk). Accepted because writer warnings are rare.
    _configure_isolated_logger(
        "sqlite_log_writer",
        log_file,
        prose_formatter,
        stream=stream,
        backup_count=backup_count,
    )

    # Structured sink: queue handler feeding a single SQLite writer thread.
    writer = sqlite_log.SqliteLogWriter(db_path)
    writer.start()
    sqlite_log.set_active_writer(writer)
    structured_handler = sqlite_log.SQLiteQueueHandler(writer)
    structured_handler.setFormatter(structured_formatter)

    prose_handler = _GzipTimedRotatingFileHandler(log_file, backup_count=backup_count)
    prose_handler.setFormatter(prose_formatter)
    stream_handler = logging.StreamHandler(stream)
    stream_handler.setFormatter(prose_formatter)

    root = logging.getLogger()
    _reset_handlers(root)
    root.setLevel(logging.INFO)
    root.addHandler(structured_handler)
    root.addHandler(prose_handler)
    root.addHandler(stream_handler)
    # Startup collection runs from here until finish_startup() (design D11).
    _begin_startup_collection(structured_formatter)

    # Suppress high-volume INFO noise from HTTP/Telegram internals.
    for noisy in ("httpx", "httpcore", "mcp.client", "telegram", "telegram.ext"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    # Component log isolation (ADR-0023): the optional graph-memory component
    # writes to a dedicated prose sink instead of the primary agent sinks.
    # Static and enablement-independent — routing exists even when the
    # component is disabled, so a disabled-notice can never leak into
    # agent_logs.sqlite. No run identity is bound for these records: the worker
    # thread never calls bind_run_context (fire-and-forget enrichment, not
    # run-scoped work). Console visibility is WARNING+ via handler level, so
    # INFO detail stays file-only.
    gm_log = graph_memory_log
    _configure_isolated_logger(
        "graph_memory",
        gm_log,
        prose_formatter,
        stream=stream,
        backup_count=backup_count,
    )

    return db_path


def _reset_handlers(root: logging.Logger) -> None:
    """Remove and close any existing root handlers (idempotent reconfigure)."""
    for handler in root.handlers[:]:
        root.removeHandler(handler)
        try:
            handler.close()
        except OSError:
            pass


# ---------------------------------------------------------------------------
# Startup warning collection (design D11)
# ---------------------------------------------------------------------------
STARTUP_RECORD_LIMIT = 200


@dataclasses.dataclass(frozen=True)
class StartupSummary:
    """Warnings and errors collected between logging setup and startup completion.

    ``records`` holds at most :data:`STARTUP_RECORD_LIMIT` masked records
    (``logger``, ``msg``, ``level`` …); the counters cover every record.
    """

    warnings: int
    errors: int
    records: tuple[dict[str, Any], ...]


class StartupCollector(logging.Handler):
    """Root handler counting WARNING+ records during startup (design D11).

    Uses the structured sink's formatter, so retained records are already
    masked. :meth:`close` detaches it; nothing is counted afterwards.
    """

    def __init__(self, formatter: logging.Formatter) -> None:
        """Create a collector that renders records with *formatter* (JSON)."""
        super().__init__(level=logging.WARNING)
        self.setFormatter(formatter)
        self._state_lock = threading.Lock()
        self._closed = False
        self._warnings = 0
        self._errors = 0
        self._records: list[dict[str, Any]] = []

    def emit(self, record: logging.LogRecord) -> None:
        """Count *record* and retain its masked rendering while under the limit."""
        with self._state_lock:
            if self._closed:
                return
            if record.levelno >= logging.ERROR:
                self._errors += 1
            else:
                self._warnings += 1
            keep = len(self._records) < STARTUP_RECORD_LIMIT
        if not keep:
            return
        try:
            rendered = json.loads(self.format(record))
        except Exception:  # noqa: BLE001 - a logging handler must never raise
            self.handleError(record)
            return
        with self._state_lock:
            if len(self._records) < STARTUP_RECORD_LIMIT:
                self._records.append(rendered)

    def close(self) -> None:
        """Stop collecting and detach from the root logger (idempotent)."""
        with self._state_lock:
            self._closed = True
        logging.getLogger().removeHandler(self)
        super().close()

    def snapshot(self) -> StartupSummary:
        """Return the current counters and retained records."""
        with self._state_lock:
            return StartupSummary(self._warnings, self._errors, tuple(self._records))


_startup_lock = threading.Lock()
_startup_state: dict[str, Any] = {}


def _begin_startup_collection(formatter: logging.Formatter) -> None:
    """Attach a fresh collector to the root logger, retiring any previous one."""
    collector = StartupCollector(formatter)
    with _startup_lock:
        previous = _startup_state.get("collector")
        _startup_state.update(collector=collector, started=time.monotonic())
    if previous is not None:
        previous.close()
    logging.getLogger().addHandler(collector)


def emit_boot_begin(agent_name: str) -> None:
    """Emit BOOT_BEGIN; ``main.py`` calls it right after :func:`setup_logging`."""
    log_event(LogEvent.BOOT_BEGIN, "boot begin", logger=get_logger(__name__), agent_name=agent_name)


def finish_startup() -> StartupSummary | None:
    """End startup collection once: close the collector and emit BOOT_END.

    Returns the collected summary on the first call after :func:`setup_logging`
    and ``None`` afterwards (idempotent). BOOT_END is emitted after the
    collector closes, so it is never counted; it is WARNING when errors > 0.
    """
    with _startup_lock:
        collector = _startup_state.pop("collector", None)
        started = _startup_state.pop("started", None)
    if collector is None:
        return None
    collector.close()
    summary = collector.snapshot()
    dur_ms = int((time.monotonic() - (started or time.monotonic())) * 1000)
    log_event(
        LogEvent.BOOT_END,
        "boot end",
        level=logging.WARNING if summary.errors > 0 else logging.INFO,
        logger=get_logger(__name__),
        dur_ms=dur_ms,
        warnings=summary.warnings,
        errors=summary.errors,
    )
    return summary


def shutdown_log_store(timeout: float | None = 5.0) -> None:
    """Drain and stop the active SQLite structured-log writer.

    This is a convenience wrapper around :func:`sqlite_log.shutdown_log_store`
    so callers in ``main.py`` do not need to import the storage module directly.

    Args:
        timeout: Seconds to wait for the writer thread to finish. ``None``
            waits indefinitely.
    """
    sqlite_log.shutdown_log_store(timeout=timeout)


# ---------------------------------------------------------------------------
# Run identity + emit helpers
# ---------------------------------------------------------------------------
_CALL_ID_BITS = 48
_call_id_counter = itertools.count(secrets.randbits(_CALL_ID_BITS))


def new_call_id() -> str:
    """Return a new process-unique call id: 12 lowercase hex characters.

    Ids come from a counter with a random start, so they never repeat within
    a process (until 2**48 calls) and differ between processes in practice.
    ``next()`` on :func:`itertools.count` is atomic under the GIL, so the
    function is safe to call from any thread.
    """
    value = next(_call_id_counter) % (1 << _CALL_ID_BITS)
    return f"{value:012x}"


def bind_run_context(
    *,
    trace: str = "",
    agent: str = "",
    prompt_id: str = "",
    parent_call_id: str = "",
    plan_step: str = "",
) -> dict:
    """Bind run-identity fields into the context-local logging state.

    Call at each run entry point (ReAct run start — the common chokepoint for
    main, sub-agent, and scheduled runs). ``agent`` is the run label (e.g.
    ``main`` or ``sa-<id>``). ``prompt_id`` is the operator-facing prompt number.
    ``parent_call_id`` is the ``call_id`` of the tool call that launched this
    run (sub-agent, plan step, diagnostic); ``plan_step`` is the plan step id
    of a plan-step or diagnostic run. Only non-empty values are bound, so a
    nested bind without them keeps already bound ones.

    A new run never inherits the enclosing call's ``call_id`` or ``step``:
    both are always unbound here, and :func:`reset_run_context` restores them.

    Returns the token mapping to pass to :func:`reset_run_context` on exit,
    so nested runs on one thread restore the parent's identity rather than
    wiping it.
    """
    # structlog treats an Ellipsis value as "not bound"; binding it (rather
    # than unbind_contextvars) yields reset tokens, keeping nesting reversible.
    data: dict[str, object] = {"call_id": ..., "step": ...}
    if trace:
        data["trace"] = trace
    if agent:
        data["agent"] = agent
    if prompt_id:
        data["prompt_id"] = prompt_id
    if parent_call_id:
        data["parent_call_id"] = parent_call_id
    if plan_step:
        data["plan_step"] = plan_step
    return dict(structlog.contextvars.bind_contextvars(**data))


@contextlib.contextmanager
def call_scope(call_id: str | None = None) -> Iterator[str]:
    """Bind a ``call_id`` for the duration of one tool or LLM call.

    Records emitted on this thread inside the block (lifecycle records,
    module warnings, shell or MCP client records) carry the id. The previous
    value is restored on exit, so nested or sequential calls never leak ids.

    Args:
        call_id: Id to bind; a new one from :func:`new_call_id` when ``None``.

    Yields:
        The bound call id.
    """
    bound = call_id or new_call_id()
    tokens = structlog.contextvars.bind_contextvars(call_id=bound)
    try:
        yield bound
    finally:
        structlog.contextvars.reset_contextvars(**tokens)


def current_call_id() -> str:
    """Return the ``call_id`` bound on this thread, or ``""`` outside a call."""
    value = structlog.contextvars.get_contextvars().get("call_id")
    return value if isinstance(value, str) else ""


_CALL_CONTEXT_KEYS = ("trace", "agent", "prompt_id", "parent_call_id", "call_id", "step")


def capture_call_context() -> dict[str, Any]:
    """Return the current run and call identity for later re-binding.

    Used when a call is deferred (operator confirmation) and completes on
    another thread; see :func:`restore_call_context`.
    """
    current = structlog.contextvars.get_contextvars()
    return {key: current[key] for key in _CALL_CONTEXT_KEYS if key in current}


@contextlib.contextmanager
def restore_call_context(captured: Mapping[str, Any]) -> Iterator[None]:
    """Re-bind identity from :func:`capture_call_context` for one block.

    Keys absent from ``captured`` are unbound inside the block so the
    completing thread's own identity never leaks into the deferred call's
    records; the thread's previous values are restored on exit.
    """
    values: dict[str, Any] = {key: captured.get(key, ...) for key in _CALL_CONTEXT_KEYS}
    tokens = structlog.contextvars.bind_contextvars(**values)
    try:
        yield
    finally:
        structlog.contextvars.reset_contextvars(**tokens)


def bind_step(step: int) -> None:
    """Bind the current ReAct step number for records on this thread.

    The run's :func:`reset_run_context` restores the pre-run value, which
    clears ``step`` at run end.
    """
    structlog.contextvars.bind_contextvars(step=step)


def reset_run_context(tokens: dict) -> None:
    """Restore context-local identity to the values captured before binding.

    Nesting-safe counterpart to :func:`bind_run_context`; unlike
    :func:`clear_run_context` it does not wipe an enclosing run's identity.
    """
    if tokens:
        structlog.contextvars.reset_contextvars(**tokens)


def clear_run_context() -> None:
    """Clear all context-local run-identity fields (call on run/thread exit)."""
    structlog.contextvars.clear_contextvars()


def get_logger(name: str | None = None):
    """Return a structlog logger, optionally named (usually ``__name__``)."""
    return structlog.get_logger(name)


_ERROR_CODE_RE = re.compile(r"^[a-z][a-z0-9_]*$")


@dataclasses.dataclass(frozen=True)
class FailureInfo:
    """Classified failure cause (design D6): ``error_type``, ``http_status``, message."""

    error_type: str
    http_status: int | None
    message: str


def _safe_getattr(obj: object, name: str) -> Any:
    """Return ``getattr(obj, name, None)``, or ``None`` when the lookup raises."""
    try:
        return getattr(obj, name, None)
    except Exception:  # hostile property must not break the caller's recovery
        return None


def _http_status_of(exc: BaseException) -> int | None:
    """Return ``exc.http_status`` or ``exc.response.status_code`` when it is an int."""
    status = _safe_getattr(exc, "http_status")
    if status is None:
        status = _safe_getattr(_safe_getattr(exc, "response"), "status_code")
    return status if isinstance(status, int) and not isinstance(status, bool) else None


def _safe_message(exc: BaseException) -> str:
    """Return ``str(exc)``, or a class-name placeholder when ``__str__`` raises."""
    try:
        return str(exc)
    except Exception:  # a broken __str__ must not override the caller's recovery
        return f"<unprintable {type(exc).__name__}>"


def classify_failure(
    failure: BaseException | Mapping[str, Any], *, with_message: bool = True
) -> FailureInfo:
    """Classify an exception or a failed tool result per the D6 table.

    Never raises for an exception input: optional attributes that raise are
    ignored and a raising ``__str__`` yields ``<unprintable Name>``. With
    ``with_message=False`` the message is not formatted at all (class-only
    sites) and is ``""``.
    """
    if isinstance(failure, BaseException):
        code = _safe_getattr(failure, "code")
        error_type = (
            code if isinstance(code, str) and _ERROR_CODE_RE.fullmatch(code)
            else type(failure).__name__
        )
        message = _safe_message(failure) if with_message else ""
        return FailureInfo(error_type, _http_status_of(failure), message)
    result = cast(Mapping[str, Any], failure)
    return FailureInfo(
        str(result.get("error_type") or "tool_error"),
        result.get("http_status"),
        str(result.get("error") or "") if with_message else "",
    )


def log_failure(
    name: str,
    msg: str,
    failure: FailureInfo,
    *,
    level: int = logging.WARNING,
    with_message: bool = True,
    **fields: Any,
) -> None:
    """Emit a structured handled-failure record (design D8) for logger *name*.

    ``error_type``, ``http_status`` (when known) and the failure message as
    ``err`` become event-dict keys through a structlog bound logger (never
    stdlib ``extra=``), so they reach the store columns. Pass
    ``with_message=False`` where the component's contract forbids retaining
    the message.
    """
    data: dict[str, Any] = {"error_type": failure.error_type}
    if failure.http_status is not None:
        data["http_status"] = failure.http_status
    if with_message and failure.message:
        data["err"] = failure.message
    data.update(fields)
    structlog.get_logger(name).log(level, msg, **data)


def log_event(
    event: LogEvent,
    message: str,
    *,
    level: int = logging.INFO,
    logger=None,
    **fields: Any,
) -> None:
    """Emit a taxonomy event with structured key-values.

    Emits ``message`` at ``level`` with ``event_type`` set to the enum value and
    any additional structured ``fields`` (e.g. ``tool``, ``exit``, ``dur_ms``,
    ``err``).
    """
    log = logger if logger is not None else structlog.get_logger()
    log.log(level, message, event_type=str(event), **fields)
