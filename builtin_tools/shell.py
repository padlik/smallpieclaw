"""Shell built-in tool: nsjail-isolated execution plus artifact logging.

Handler module: ``ShellTools`` holds a back-reference to the ``BuiltinExecutor``
façade (``owner``) and reads constructor-time settings (``default_timeout``,
``max_output``, ``_data_dir``, ``_state_home``, ``_shell_*``) via it at call
time. Confirmation is
staged only through ``owner._requires_confirmation`` (Decision 8 seam
constraint); no lifecycle logging happens here. Every command runs only
through a fresh nsjail launch (no host shell, subprocess or PTY fallback); the
launcher subprocess is started without a shell and receives the SEC-01
anonymous config descriptor. ``select`` stays function-local; the
``builtin_executor`` import is under ``TYPE_CHECKING`` only.
"""

from __future__ import annotations

import codecs
import logging
import math
import os
import re
import secrets
import signal
import subprocess
import sys
import time
from typing import TYPE_CHECKING, Callable, Optional, Protocol

import agent_logging
from nsjail_handoff import (
    NSJAIL_CONFIG_LOAD_EXIT,
    ConfigLoadTracker,
    NsjailConfigHandoffError,
    open_config_fd,
)
from outcome_utils import with_execution
from builtin_tools.patterns import _is_dangerous_shell
from builtin_tools.text_utils import _truncate_tail
from builtin_tools.text_utils import redact_vault_secrets
from secret_masking import masking_needles

if TYPE_CHECKING:
    from builtin_executor import BuiltinExecutor

logger = logging.getLogger(__name__)


def _log_tool_failure(
    msg: str, exc: BaseException, *, level: int = logging.WARNING,
    with_message: bool = True, **fields: object,
) -> None:
    """Record a handled built-in tool failure with ``error_type``/``err`` as fields (design D8)."""
    agent_logging.log_failure(
        __name__, msg, agent_logging.classify_failure(exc, with_message=with_message),
        level=level, with_message=with_message, **fields,
    )


class _SupportsClose(Protocol):
    """Protocol for file-like objects that support close()."""

    def close(self) -> None: ...


class _SupportsWriteClose(Protocol):
    """Protocol for file-like objects that support write() and close()."""

    def write(self, text: str, /) -> int: ...
    def close(self) -> None: ...


def _spawn(nsjail_cmd: list[str], pass_fds: tuple[int, ...] = ()) -> subprocess.Popen:
    """Start the nsjail launcher argv (never a host shell) in a new process group.

    ``pass_fds`` lists the anonymous config descriptor; it is the only extra
    descriptor the child inherits (``close_fds`` stays on), and stdin is left
    untouched for the command.

    Returns the ``Popen`` object with stdout/stderr piped.
    """
    popen_kwargs: dict = {}
    if sys.platform != "win32":
        popen_kwargs["start_new_session"] = True
    else:  # pragma: no cover - Windows-only
        popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    if pass_fds:
        popen_kwargs["pass_fds"] = tuple(pass_fds)
    return subprocess.Popen(
        nsjail_cmd, shell=False,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        **popen_kwargs,
    )


def _pump_streams(
    proc: subprocess.Popen,
    deadline: float,
    append_stdout: Callable[[str], None],
    append_stderr: Callable[[str], None],
) -> bool:
    """Non-blocking select loop that reads stdout/stderr until EOF or timeout.

    Returns ``True`` if the process timed out, ``False`` otherwise.
    """
    import select as _select

    def _close_pipe(pipe) -> None:
        try:
            pipe.close()
        except (OSError, ValueError):
            pass

    # Per-stream incremental UTF-8 decoders keep multibyte characters that
    # straddle os.read() chunk boundaries intact.
    streams: dict[int, tuple[object, Callable[[str], None], codecs.IncrementalDecoder]] = {}
    for _pipe, _append in ((proc.stdout, append_stdout), (proc.stderr, append_stderr)):
        if _pipe is None:
            continue
        try:
            os.set_blocking(_pipe.fileno(), False)
            streams[_pipe.fileno()] = (
                _pipe, _append, codecs.getincrementaldecoder("utf-8")(errors="replace"),
            )
        except (OSError, ValueError):
            _close_pipe(_pipe)

    timed_out = False
    while streams:
        now = time.monotonic()
        if not timed_out and proc.poll() is None and now >= deadline:
            timed_out = True
            break

        # If the shell has exited and no stream is immediately readable,
        # return without waiting for EOF: escaped descendants can keep pipe
        # fds open indefinitely.
        select_timeout = 0.05 if proc.poll() is not None else max(0.0, min(0.1, deadline - now))
        try:
            ready, _, _ = _select.select(list(streams), [], [], select_timeout)
        except (OSError, ValueError):
            break
        if not ready and proc.poll() is not None:
            break
        for fd in ready:
            pipe, append, decoder = streams.get(fd, (None, None, None))
            if pipe is None or append is None or decoder is None:
                continue
            while True:
                try:
                    chunk = os.read(fd, 4096)
                except BlockingIOError:
                    break
                except OSError:
                    append(decoder.decode(b"", final=True))
                    streams.pop(fd, None)
                    _close_pipe(pipe)
                    break
                if not chunk:
                    append(decoder.decode(b"", final=True))
                    streams.pop(fd, None)
                    _close_pipe(pipe)
                    break
                append(decoder.decode(chunk))

    for _pipe, _append, _decoder in list(streams.values()):
        _append(_decoder.decode(b"", final=True))
        _close_pipe(_pipe)
    streams.clear()

    return timed_out


def _kill_tree(proc: subprocess.Popen) -> None:
    """Kill the whole process group (POSIX) or the process (Windows)."""
    if sys.platform != "win32":
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            return
        except (OSError, ProcessLookupError):
            pass
    try:
        proc.kill()
    except OSError:
        pass


class _ShellArtifactLog:
    """Wrapper around a run-specific shell artifact log file.

    Handles incremental stdout/stderr writes, the stderr separator header,
    and best-effort disable-on-error semantics.  When a write fails the log
    is silently closed and unlinked so a partial artifact is never exposed.
    """

    def __init__(
        self,
        fh: Optional[_SupportsWriteClose],
        path: Optional[str],
        max_output: int,
    ) -> None:
        self._fh = fh
        self._path = path
        self._max_output = max_output
        self._stderr_header_written = False
        self._disabled = False

    def write_stdout(self, text: str) -> None:
        """Append stdout text to the artifact log if active."""
        self._write(text)

    def write_stderr(self, text: str) -> None:
        """Append stderr text to the artifact log, inserting the header once."""
        if self._fh is None or self._disabled:
            return
        if text and not self._stderr_header_written:
            self._write("\n--- stderr ---\n")
            self._stderr_header_written = True
        self._write(text)

    def _write(self, text: str) -> None:
        if not text or self._disabled:
            return
        if self._fh is None:
            return
        try:
            self._fh.write(text)
        except OSError as exc:
            _log_tool_failure("Shell artifact log write failed; artifact disabled", exc)
            self.disable()

    def disable(self) -> None:
        """Silently close and unlink the artifact log on write failure."""
        if self._disabled:
            return
        self._disabled = True
        fh, path = self._fh, self._path
        self._fh = None
        self._path = None
        if fh is not None:
            try:
                fh.close()
            except OSError:
                pass
        if path is not None:
            try:
                os.unlink(path)
            except OSError:
                pass

    def finalize(
        self,
        shell: ShellTools,
        total_chars: int,
        caller_tag: str = "",
    ) -> Optional[str]:
        """Delegate finalization to the ShellTools owner and return the kept path or None."""
        return shell._finalize_shell_log(self._fh, self._path, total_chars, caller_tag)


class _StreamAccumulator:
    """Rolling tail + total-char counters for stdout and stderr streams."""

    def __init__(self, max_output: int) -> None:
        self._max_output = max_output
        self._tail_out = ""
        self._tail_err = ""
        self._total_out = 0
        self._total_err = 0

    def append_stdout(self, text: str) -> None:
        """Add stdout text to the rolling tail and total counter."""
        if not text:
            return
        self._total_out += len(text)
        self._tail_out = (self._tail_out + text)[-self._max_output:]

    def append_stderr(self, text: str) -> None:
        """Add stderr text to the rolling tail and total counter."""
        if not text:
            return
        self._total_err += len(text)
        self._tail_err = (self._tail_err + text)[-self._max_output:]

    def truncated_output(self) -> str:
        """Return the truncated stdout representation."""
        return _truncate_tail(self._tail_out, self._total_out, self._max_output)

    def truncated_error(self) -> str:
        """Return the truncated stderr representation."""
        return _truncate_tail(self._tail_err, self._total_err, self._max_output)

    @property
    def total_combined(self) -> int:
        """Combined stdout + stderr character count."""
        return self._total_out + self._total_err


def _classify_exit(
    returncode: int,
    output: str,
    error: str,
    elapsed_ms: float,
    full_log_path: Optional[str],
    *,
    timed_out: bool,
    timeout: int,
    is_nsjail_error: bool,
) -> dict:
    """Classify the exit code and build the result dict.

    Handles timeout, nsjail-error, stderr→stdout promotion, and
    standard error-type classification (permission_denied, command_not_found,
    file_not_found).
    """
    if timed_out:
        timeout_error = f"Command timed out after {timeout}s."
        if error.strip():
            timeout_error = f"{timeout_error}\nstderr:\n{error}"
        return {
            "success": False,
            "output": output,
            "error": timeout_error,
            "exit_code": -1,
            "elapsed_ms": round(elapsed_ms),
            "full_log_path": full_log_path,
            "error_type": "tool_timeout",
            "recoverable": True,
            "suggestion": "Try the command again with a longer timeout.",
        }
    if is_nsjail_error:
        # An nsjail-style "[E][" line can come from nsjail or from the jailed
        # command itself; it is not evidence that the command did not run.
        return {
            "success": False,
            "output": output,
            "error": error,
            "exit_code": returncode,
            "elapsed_ms": round(elapsed_ms),
            "full_log_path": full_log_path,
            "error_type": "nsjail_error",
            "recoverable": False,
            "suggestion": (
                "nsjail or the command reported an error. Whether the command "
                "started could not be determined, so do not assume it had no "
                "effect. If nsjail failed to set up the sandbox, check kernel "
                "namespace permissions, cgroup availability and the nsjail binary."
            ),
        }

    error_type = ""
    recoverable = False
    suggestion = ""
    if returncode != 0:
        error_lower = error.lower()
        output_lower = output.lower()
        combined = f"{error_lower}\n{output_lower}"
        if "permission denied" in combined:
            error_type = "permission_denied"
            recoverable = False
            suggestion = "Check file permissions or use sudo."
        elif "command not found" in combined or ("not found" in error_lower and "file" not in error_lower):
            error_type = "command_not_found"
            recoverable = False
            suggestion = "Check the command name or install the missing executable."
        elif "no such file or directory" in combined:
            error_type = "file_not_found"
            recoverable = False
            suggestion = "Check the file path or create the missing file."
    return {
        "success": returncode == 0,
        "output": output,
        "error": error,
        "exit_code": returncode,
        "elapsed_ms": round(elapsed_ms),
        "full_log_path": full_log_path,
        "error_type": error_type,
        "recoverable": recoverable,
        "suggestion": suggestion,
    }


def _config_load_failure_result(
    returncode: int, output: str, error: str, elapsed_ms: float,
    full_log_path: Optional[str] = None,
) -> dict:
    """Result for an nsjail config-load failure (the command was not started)."""
    return {
        "success": False,
        "output": output,
        "error": error,
        "exit_code": returncode,
        "elapsed_ms": round(elapsed_ms),
        "full_log_path": full_log_path,
        "error_type": "nsjail_config_handoff",
        "recoverable": False,
        "suggestion": (
            "nsjail could not load its configuration from the anonymous config "
            "descriptor, so it did not start the command. Check that this nsjail "
            "build accepts --config /proc/self/fd/N (nsjail 2.9 or later), that "
            "/proc is mounted on the host, and the nsjail error above."
        ),
    }


def _prep_refusal(step: str, exc: BaseException) -> dict:
    """Sanitized refusal for a failure preparing the nsjail launch (before any launch)."""
    _log_tool_failure(
        "nsjail launch preparation failed", exc, level=logging.ERROR, with_message=False, step=step
    )
    return {
        "success": False,
        "output": "",
        "error": f"nsjail launch preparation failed ({type(exc).__name__}); the command was not run.",
        "exit_code": -1,
        "error_type": "nsjail_config_handoff",
        "recoverable": False,
        "suggestion": (
            "The sandbox launch could not be prepared, so the command did not run. "
            "Check the agent log for this trace (log_query), then retry the call."
        ),
    }


# nsjail failures after the launcher started that get a diagnostics pointer
# (``nsjail_error`` is ambiguous: it may also be command output).
_NSJAIL_SETUP_FAILURE_TYPES = frozenset({"nsjail_error", "nsjail_config_handoff"})


def _annotate_setup_failure(result: dict, use_scope: bool) -> dict:
    """Add launch mode and a diagnostics pointer to a recognized setup failure.

    Adds ``nsjail_launch_mode`` (``direct``/``scope``) and appends one
    sentence to ``suggestion`` pointing at where nsjail's own output already
    is: the existing (vault-redacted) full-output artifact, the ``error``
    field, or — when stderr is empty — the agent log.  Logs one warning with
    type, mode, exit status and presence flags only; no stderr, config,
    argv, command, environment or descriptor content is copied.
    """
    mode = "scope" if use_scope else "direct"
    has_stderr = bool(str(result.get("error") or "").strip())
    has_artifact = bool(result.get("full_log_path"))
    if has_artifact:
        pointer = "nsjail's full output was saved; see the full output path in the result."
    elif has_stderr:
        pointer = "See nsjail's own messages in the error field."
    else:
        pointer = (
            "nsjail printed no diagnostics; check the agent log for this trace "
            "(log_query) and the nsjail installation."
        )
    agent_logging.log_failure(
        __name__,
        f"nsjail reported failure: mode={mode} exit={result.get('exit_code')} "
        f"stderr={'present' if has_stderr else 'empty'} artifact={'yes' if has_artifact else 'no'}",
        agent_logging.classify_failure(result, with_message=False),
        with_message=False,
        mode=mode, exit_code=result.get("exit_code"),
        stderr="present" if has_stderr else "empty", artifact=has_artifact,
    )
    annotated = dict(result)
    annotated["nsjail_launch_mode"] = mode
    base = str(result.get("suggestion") or "").rstrip()
    annotated["suggestion"] = f"{base} {pointer}" if base else pointer
    return annotated


def _launcher_start_failure(nsjail_cmd: list[str], exc: OSError) -> dict:
    """Result for an OSError starting nsjail or its ``systemd-run`` scope wrapper.

    The sandbox process never started, so the command did not run.  Only the
    launcher name and the OS error (errno name, number, message) are reported;
    the argv, command, config path and environment are never included.
    """
    import errno as _errno

    launcher = "systemd-run" if nsjail_cmd and nsjail_cmd[0] == "systemd-run" else "nsjail"
    if exc.errno is not None:
        name = _errno.errorcode.get(exc.errno, "errno")
        detail = f"{name} ({exc.errno}): {exc.strerror or os.strerror(exc.errno)}"
    else:
        detail = type(exc).__name__
    _log_tool_failure(
        "nsjail launcher could not start", exc, level=logging.ERROR, with_message=False,
        launcher=launcher, detail=detail,
    )
    if launcher == "systemd-run":
        suggestion = (
            "The systemd-run scope wrapper could not be started, so the command did "
            "not run. Check that systemd-run is installed and executable and that a "
            "systemd user session is available, then retry the call."
        )
    else:
        suggestion = (
            "The nsjail binary could not be started, so the command did not run. "
            "Check that nsjail is installed, on PATH and executable by the agent "
            "user, then retry the call."
        )
    return {
        "success": False,
        "output": "",
        "error": f"Could not start sandbox launcher {launcher}: {detail}",
        "exit_code": -1,
        "error_type": "nsjail_launch_failed",
        "recoverable": False,
        "suggestion": suggestion,
    }


def _config_handoff_refusal(exc: NsjailConfigHandoffError) -> dict:
    """Return the fail-closed result for a failed anonymous config handoff."""
    _log_tool_failure("nsjail config handoff failed", exc, level=logging.ERROR)
    return {
        "success": False,
        "output": "",
        "error": str(exc),
        "exit_code": -1,
        "error_type": "nsjail_config_handoff",
        "recoverable": False,
        "suggestion": (
            "The sandbox could not receive its configuration, so the command did "
            "not run. The nsjail backend needs Linux anonymous memory files "
            "(memfd_create) and a free file descriptor; check the host kernel, "
            "seccomp/container restrictions and the open-file limit, then retry."
        ),
    }


# Results that establish the command was not started (refused disposition).
_NOT_STARTED_TYPES = frozenset(
    {"shell_unavailable", "nsjail_config_handoff", "nsjail_launch_failed"}
)


def _startup_unavailable(reason: str) -> dict:
    """Refusal for a shell whose startup prerequisites were missing."""
    detail = f" ({reason})" if reason else ""
    return {
        "success": False,
        "output": "",
        "error": f"Built-in shell is unavailable: nsjail isolation was not ready at startup{detail}.",
        "exit_code": -1,
        "error_type": "shell_unavailable",
        "recoverable": False,
        "suggestion": (
            "The command was not run. Restore the missing prerequisite and restart "
            "the agent to enable shell; other tools remain available."
        ),
    }


def _launcher_missing() -> dict:
    """Refusal for a call made while nsjail is absent from PATH after startup."""
    return {
        "success": False,
        "output": "",
        "error": "Could not find sandbox launcher nsjail on PATH.",
        "exit_code": -1,
        "error_type": "nsjail_launch_failed",
        "recoverable": False,
        "suggestion": (
            "The command was not run. Restore nsjail on PATH, then retry the call; "
            "no restart is needed."
        ),
    }


# Largest accepted shell timeout in seconds: INT32_MAX.  It fits every C-level
# timeout representation the launch path relies on (nsjail ``time_limit``,
# ``select``/``waitpid`` timeouts) and stays below ``threading.TIMEOUT_MAX``.
_MAX_TIMEOUT_SECONDS = 2_147_483_647


def _parse_timeout(raw: object) -> Optional[int]:
    """Return the shell timeout in whole seconds, or ``None`` when invalid.

    Accepts integers, integral floats and decimal-integer strings (surrounding
    whitespace and leading zeros allowed); the result must be between 1 and
    :data:`_MAX_TIMEOUT_SECONDS`.  Booleans, fractions, non-finite numbers,
    oversized values and other types are invalid.  Never raises.
    """
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        value = raw
    elif isinstance(raw, float):
        if not math.isfinite(raw) or not raw.is_integer() or abs(raw) > _MAX_TIMEOUT_SECONDS:
            return None
        value = int(raw)
    elif isinstance(raw, str):
        # Bounded digit count so int() never sees an oversized string.
        match = re.fullmatch(r"([+-]?)0*(\d{1,10})", raw.strip())
        if match is None:
            return None
        value = int(match.group(1) + match.group(2))
    else:
        return None
    return value if 1 <= value <= _MAX_TIMEOUT_SECONDS else None


def _invalid_timeout() -> dict:
    """Sanitized, actionable refusal for an invalid ``timeout`` argument."""
    return {
        "success": False,
        "output": "",
        "error": (
            "Invalid shell argument: timeout must be a positive integer number of "
            f"seconds, at most {_MAX_TIMEOUT_SECONDS}."
        ),
        "exit_code": -1,
        "error_type": "validation_error",
        "recoverable": True,
        "suggestion": (
            "The command was not run. Retry with timeout as a whole number of "
            f"seconds from 1 to {_MAX_TIMEOUT_SECONDS}, or omit it to use the default "
            "(agent.tool_timeout, which must satisfy the same rule)."
        ),
    }


class ShellTools:
    """Shell tool handlers: every command runs in a fresh nsjail sandbox."""

    def __init__(self, owner: BuiltinExecutor) -> None:
        self._owner = owner

    def _isolation_refusal(self) -> Optional[dict]:
        """Shared execution gate: a refusal when isolation is unavailable, else None.

        Applied before confirmation is staged and again for every run,
        including approved runs, so no caller can reach a host backend.
        """
        owner = self._owner
        if not owner.shell_startup_ready or owner._nsjail_builder is None:
            return _startup_unavailable(owner.shell_unavailable_reason)
        import shutil as _shutil

        if _shutil.which("nsjail") is None:
            logger.warning("nsjail launcher not found on PATH; refusing this shell call")
            return _launcher_missing()
        return None

    def _timeout_of(self, args: dict) -> Optional[int]:
        """Return the validated timeout for *args* (default when absent), else ``None``."""
        raw = args["timeout"] if "timeout" in args else self._owner.default_timeout
        return _parse_timeout(raw)

    def _should_confirm(self, category: str) -> bool:
        """Decide whether a dangerous shell pattern requires confirmation.

        Uses ``shell_nsjail_confirm_mode`` for isolated calls:
        - ``"always"`` (default): confirm all dangerous patterns regardless of category.
        - ``"adaptive"``: skip confirmation for ``network`` category patterns when
          nsjail network isolation is active (``allow_net = false``).
          All other categories (including ``resource``) still confirm.
        - ``"never"``: skip confirmation for all dangerous patterns.

        Confirms defensively when isolation was not ready at startup (such calls
        are refused by the execution gate before reaching this point).
        """
        if not self._owner.shell_startup_ready:
            return True
        mode = self._owner._shell_nsjail_confirm_mode
        if mode == "never":
            return False
        if mode == "adaptive":
            # Only skip network-category commands when the sandbox has network isolation.
            # resource (fork bomb) always confirms — rlimit_nproc is user-wide, not per-jail.
            if category == "network" and not self._owner._allow_net:
                return False
            return True
        return True  # "always"

    def _exec_shell(self, args: dict, caller_depth: int = 0, caller_tag: str = "",
                    chunk_callback: Optional[Callable[[str], None]] = None,
                    scheduled: bool = False) -> dict:
        """Gate, optionally stage confirmation, then run the command in nsjail."""
        command = str(args.get("command", "")).strip()
        if not command:
            return with_execution(
                {"success": False, "output": "", "error": "No command provided.", "exit_code": -1},
                "refused",
            )
        refusal = self._isolation_refusal()
        if refusal is not None:
            return with_execution(refusal, "refused")
        if self._timeout_of(args) is None:
            return with_execution(_invalid_timeout(), "refused")

        dangerous, reason, category = _is_dangerous_shell(command)
        if dangerous and self._should_confirm(category):
            desc = f"Run shell command: <code>{command}</code>\n⚠️ Reason for confirmation: {reason}"
            return self._owner._requires_confirmation(
                "shell", args, desc, caller_depth=caller_depth, caller_tag=caller_tag,
                scheduled=scheduled,
            )

        return self._run_shell(args, caller_tag=caller_tag, chunk_callback=chunk_callback)

    def _run_shell(self, args: dict, caller_tag: str = "",
                   chunk_callback: Optional[Callable[[str], None]] = None) -> dict:
        """Run the command in a fresh nsjail sandbox after the shared execution gate.

        Also the post-approval runner. ``chunk_callback`` is accepted for
        interface compatibility; isolated output is not streamed.
        """
        if not str(args.get("command", "")).strip():
            return with_execution(
                {"success": False, "output": "", "error": "No command provided.", "exit_code": -1},
                "refused",
            )
        refusal = self._isolation_refusal()
        if refusal is not None:
            return with_execution(refusal, "refused")
        timeout = self._timeout_of(args)
        if timeout is None:
            return with_execution(_invalid_timeout(), "refused")
        args = {**args, "timeout": timeout}
        result = self._mask_result(self._run_shell_nsjail(args, caller_tag=caller_tag))
        # Only established non-starts are refusals; anything else may have run.
        disposition = "refused" if result.get("error_type") in _NOT_STARTED_TYPES else "executed"
        return with_execution(result, disposition)

    def _mask_result(self, result: dict) -> dict:
        """Mask every shared-registry value in the returned ``output``/``error`` text."""
        needles = masking_needles(self._owner)
        if not needles:
            return result
        masked = dict(result)
        for key in ("output", "error"):
            if isinstance(masked.get(key), str):
                masked[key] = redact_vault_secrets(masked[key], needles)
        return masked

    def _open_shell_log(self, caller_tag: str = "", conv_id: str = "") -> tuple[Optional[_SupportsWriteClose], Optional[str]]:
        """Open a run-specific artifact log file for incremental writing.

        Returns (file_handle, absolute_path) or (None, None) on failure.
        The caller must close the file handle and call _finalize_shell_log to
        either keep or remove the file.

        Shell logs can contain sensitive command output, so the directory is
        created owner-only (0700) and the file owner-only (0600).
        """
        try:
            conv_id = conv_id or self._owner.conversation_id or "default"
            log_dir = os.path.join(
                self._owner._state_home, "session_logs", conv_id
            )
            os.makedirs(log_dir, mode=0o700, exist_ok=True)
            # makedirs honours mode only when creating; tighten an existing dir.
            try:
                os.chmod(log_dir, 0o700)
            except OSError:
                pass
            ts = time.strftime("%Y%m%d-%H%M%S")
            fname = f"shell-{ts}-{secrets.token_hex(4)}.log"
            path = os.path.abspath(os.path.join(log_dir, fname))
            # O_EXCL guarantees we created the file; 0o600 → owner read/write only.
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            fh = os.fdopen(fd, "w", encoding="utf-8", errors="replace")
            return fh, path
        except OSError as exc:
            _log_tool_failure("Shell artifact log could not be opened", exc)
            return None, None

    def _finalize_shell_log(self, fh, path: Optional[str], total_chars: int,
                            caller_tag: str = "") -> Optional[str]:
        """Close the artifact file and decide whether to keep or delete it.

        Keeps the file (and returns path) only when total_chars exceeds
        max_output.  Oversized artifacts are relocated to the run's results
        subdirectory under ``<results_dir>/<trace-id>/`` so they can be retrieved
        via ``file_read``.  Vault-secret redaction is applied before the
        artifact is retained.
        """
        if fh is not None:
            try:
                fh.close()
            except OSError:
                pass
        if path is None:
            return None
        if total_chars <= self._owner.max_output:
            try:
                os.unlink(path)
            except OSError:
                pass
            return None

        # Relocate oversized artifacts to the results directory when available.
        results_dir = getattr(self._owner._paths, "results_dir", "")
        if results_dir:
            trace_id = self._extract_trace_id(caller_tag)
            dest_dir = os.path.join(results_dir, trace_id)
            try:
                os.makedirs(dest_dir, mode=0o700, exist_ok=True)
                dest_path = os.path.join(dest_dir, os.path.basename(path))
                # Avoid collisions while preserving the shell-* name.
                counter = 0
                unique_path = dest_path
                while os.path.exists(unique_path):
                    counter += 1
                    base, ext = os.path.splitext(dest_path)
                    unique_path = f"{base}-{counter}{ext}"
                os.replace(path, unique_path)
                path = unique_path
            except OSError as exc:
                _log_tool_failure(
                    "Shell artifact could not be relocated; left in session_logs", exc, path=dest_dir
                )
        else:
            logger.warning(
                "Built-in shell: results_dir unset — oversized artifact left in session_logs "
                "for backward compatibility"
            )

        logger.info("Built-in shell: full output (%d chars) saved to %s",
                    total_chars, path)
        _secrets = masking_needles(self._owner)
        if _secrets:
            _REDACT_SIZE_LIMIT = 10 * 1024 * 1024  # 10 MB
            try:
                file_size = os.path.getsize(path)
            except OSError:
                file_size = 0
            if file_size > _REDACT_SIZE_LIMIT:
                try:
                    os.unlink(path)
                except OSError:
                    pass
                logger.warning(
                    "session log at %s exceeded redaction size limit (%d bytes) — deleted",
                    path,
                    file_size,
                )
                return None
            _tmp = path + '.tmp'
            try:
                with open(path, 'r', encoding='utf-8', errors='replace') as _f:
                    _content = _f.read()
                _content = redact_vault_secrets(_content, _secrets)
                with open(_tmp, 'w', encoding='utf-8') as _f:
                    _f.write(_content)
                try:
                    os.chmod(_tmp, 0o600)
                except OSError:
                    pass
                os.replace(_tmp, path)
            except OSError as exc:
                _log_tool_failure(
                    "Shell artifact redaction rewrite failed; artifact kept without file-level redaction",
                    exc,
                    path=path,
                )
                try:
                    os.unlink(_tmp)
                except OSError:
                    pass
        return path

    @staticmethod
    def _extract_trace_id(caller_tag: str) -> str:
        """Extract the trace id from a caller_tag, or return a fresh one.

        The executor's dispatch context passes ``caller_tag`` as
        ``"<label> <trace-id>"`` (e.g. ``"main r-deadbeef"``).  When no trace id
        is present, a new trace id is generated for the artifact subdir.
        """
        parts = caller_tag.split()
        for part in parts:
            if part.startswith("r-") and len(part) >= 3:
                return part
        from trace_context import new_trace_id
        return new_trace_id()

    def _run_shell_nsjail(self, args: dict, caller_tag: str = "") -> dict:
        """Run a shell command inside an nsjail sandbox.

        Renders the per-call config in memory via ``NsjailConfigBuilder``,
        places it in a fresh anonymous descriptor owned by this call, and
        delegates to ``_run_launcher`` with ``--config
        /proc/self/fd/N`` and that descriptor as the only extra inherited fd
        (reusing the same select() loop, output truncation, artifact logging,
        and error classification).  The descriptor is closed in a ``finally``
        block; no named launch file is created.  If the anonymous input cannot
        be prepared the call is refused without running the command anywhere.
        ``shell_nsjail_dump_config_on_error`` no longer writes a copy: no
        destination can be positively proven host-only, so the dump is
        skipped with a warning (fail closed).  The descriptor is never reopened.

        Never falls back to host execution: callers pass the shared
        execution gate first, and a missing builder is refused here.
        """
        builder = self._owner._nsjail_builder
        if builder is None:
            return _startup_unavailable(self._owner.shell_unavailable_reason)

        conv_id = self._owner.conversation_id or "default"
        command = str(args.get("command", "")).strip()
        timeout = int(args.get("timeout", self._owner.default_timeout))
        with self._owner._shell_env_lock:
            env_snapshot = dict(self._owner._shell_env)
        try:
            launch = builder.render(command, timeout, shell_env=env_snapshot)
        except Exception as exc:  # noqa: BLE001 - prelaunch only; reported sanitized
            return _prep_refusal("render", exc)
        try:
            config_fd = open_config_fd(launch.config_text)
        except NsjailConfigHandoffError as exc:
            # Fail closed: no anonymous config input, so the command runs
            # neither in nsjail nor on the host.  No named-file fallback.
            return _config_handoff_refusal(exc)

        try:
            try:
                nsjail_cmd = launch.argv(config_fd)
            except Exception as exc:  # noqa: BLE001 - prelaunch only; reported sanitized
                return _prep_refusal("argv", exc)
            result = self._run_launcher(
                args, nsjail_cmd=nsjail_cmd, caller_tag=caller_tag,
                conv_id=conv_id, pass_fds=(config_fd,),
                config_path=f"/proc/self/fd/{config_fd}",
            )
            if result.get("error_type") in _NSJAIL_SETUP_FAILURE_TYPES:
                result = _annotate_setup_failure(result, launch.use_scope)
            # Optional setup-failure dump: requested but not provably host-only.
            if (
                result.get("error_type") in ("nsjail_error", "nsjail_config_handoff")
                and self._owner._shell_nsjail_dump_config_on_error
            ):
                # No destination can be positively proven unreachable from
                # the jail, so the dump is skipped (fail closed) rather than
                # written on a path-only assumption.
                logger.warning(
                    "nsjail: config dump skipped — no host-only destination can be "
                    "verified; set shell_nsjail_dump_config_on_error = false to "
                    "silence this warning"
                )
            return result
        finally:
            try:
                os.close(config_fd)
            except OSError as exc:
                _log_tool_failure("nsjail config descriptor close failed", exc, fd=config_fd)

    def _run_launcher(self, args: dict, nsjail_cmd: list[str], *, caller_tag: str = "",
                      conv_id: str = "",
                      pass_fds: tuple[int, ...] = (),
                      config_path: str = "") -> dict:
        """Run the nsjail launcher argv and classify its outcome.

        The command text reaches the sandbox only through the rendered config;
        it is never interpreted by a host shell.
        """
        command = str(args.get("command", "")).strip()
        timeout = int(args.get("timeout", self._owner.default_timeout))
        logger.info("Built-in shell (nsjail) executing: %s", command[:120])
        _start = time.monotonic()

        # Open artifact log for incremental writing; kept only if output is large.
        _log_fh, _artifact_path = self._open_shell_log(caller_tag, conv_id=conv_id)
        artifact_log = _ShellArtifactLog(_log_fh, _artifact_path, self._owner.max_output)
        accumulator = _StreamAccumulator(self._owner.max_output)

        try:
            proc = _spawn(nsjail_cmd, pass_fds=pass_fds)
        except OSError as exc:
            artifact_log.disable()
            return _launcher_start_failure(nsjail_cmd, exc)

        def _append_stdout(text: str) -> None:
            accumulator.append_stdout(text)
            artifact_log.write_stdout(text)

        # Startup state is tracked on the raw stream, independently of the
        # rolling output buffer and truncation.
        tracker = ConfigLoadTracker(config_path) if config_path else None

        def _append_stderr(text: str) -> None:
            if tracker is not None:
                tracker.feed(text)
            accumulator.append_stderr(text)
            artifact_log.write_stderr(text)

        deadline = _start + timeout
        timed_out = _pump_streams(proc, deadline, _append_stdout, _append_stderr)

        if timed_out:
            _kill_tree(proc)
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass

        if proc.poll() is None and not timed_out:
            try:
                proc.wait(timeout=max(0.0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                timed_out = True
                _kill_tree(proc)
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass

        elapsed_ms = (time.monotonic() - _start) * 1000.0
        full_log_path = artifact_log.finalize(self, accumulator.total_combined, caller_tag)

        # Build truncated outputs from rolling tails using correct total counts.
        output = accumulator.truncated_output()
        error = accumulator.truncated_error()

        returncode = proc.returncode if not timed_out else -1

        is_config_load_error = (
            tracker is not None
            and tracker.config_load_failed
            and not timed_out
            and returncode == NSJAIL_CONFIG_LOAD_EXIT
            and not output.strip()
        )
        # Detect nsjail-own failures before any stderr→output promotion.
        is_nsjail_error = (
            not timed_out
            and returncode != 0
            and "[E][" in error
        )

        if not timed_out and returncode != 0 and not output.strip() and error:
            if not (is_nsjail_error or is_config_load_error):
                output = error
                error = ""

        if full_log_path:
            notice = f"\n[full output saved to: {full_log_path} — use file_read to view it]"
            output = output + notice

        logger.info(
            "Built-in shell exit=%s stdout=%d stderr=%d chars in %.0fms",
            returncode, accumulator._total_out, accumulator._total_err, elapsed_ms,
        )

        if is_config_load_error:
            return _config_load_failure_result(
                returncode, output, error, elapsed_ms, full_log_path,
            )
        return _classify_exit(
            returncode, output, error, elapsed_ms, full_log_path,
            timed_out=timed_out, timeout=timeout, is_nsjail_error=is_nsjail_error,
        )
