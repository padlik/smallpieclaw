"""Shell built-in tool: subprocess and PTY backends plus artifact logging.

Handler module: ``ShellTools`` holds a back-reference to the ``BuiltinExecutor``
façade (``owner``) and reads constructor-time settings (``default_timeout``,
``max_output``, ``_data_dir``, ``_state_home``, ``_shell_*``) via it at call
time. Confirmation is
staged only through ``owner._requires_confirmation`` (Decision 8 seam
constraint); no lifecycle logging happens here. The PTY fallback,
process-group kill, and incremental UTF-8 decode behaviour are preserved
verbatim. Heavy/optional imports (``select``, ``ptyprocess``) stay
function-local; the ``builtin_executor`` import is under ``TYPE_CHECKING`` only.
"""

from __future__ import annotations

import codecs
import logging
import os
import re as _re
import secrets
import signal
import subprocess
import sys
import time
from typing import TYPE_CHECKING, Callable, Optional, Protocol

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

if TYPE_CHECKING:
    from builtin_executor import BuiltinExecutor

logger = logging.getLogger(__name__)


class _SupportsClose(Protocol):
    """Protocol for file-like objects that support close()."""

    def close(self) -> None: ...


class _SupportsWriteClose(Protocol):
    """Protocol for file-like objects that support write() and close()."""

    def write(self, text: str, /) -> int: ...
    def close(self) -> None: ...


def _spawn(
    command: str,
    nsjail_cmd: Optional[list[str]] = None,
    pass_fds: tuple[int, ...] = (),
) -> subprocess.Popen:
    """Start the shell command (or nsjail wrapper) in a new process group.

    ``pass_fds`` (nsjail only) lists the anonymous config descriptor; it is the
    only extra descriptor the child inherits (``close_fds`` stays on), and
    stdin is left untouched for the command.

    Returns the ``Popen`` object with stdout/stderr piped.
    """
    popen_kwargs: dict = {}
    if sys.platform != "win32":
        popen_kwargs["start_new_session"] = True
    else:  # pragma: no cover - Windows-only
        popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)

    if nsjail_cmd is not None:
        if pass_fds:
            popen_kwargs["pass_fds"] = tuple(pass_fds)
        return subprocess.Popen(
            nsjail_cmd, shell=False,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            **popen_kwargs,
        )
    return subprocess.Popen(
        command, shell=True,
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
        except OSError:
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

    def append_output(self, text: str) -> None:
        """Add merged stdout/stderr text (PTY single-stream) to the rolling tail."""
        self.append_stdout(text)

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


def _process_pty_chunk(
    chunk: str,
    accumulator: _StreamAccumulator,
    artifact_log: _ShellArtifactLog,
    chunk_callback: Optional[Callable[[str], None]],
    streaming: bool,
    ansi_re: _re.Pattern[str],
) -> None:
    """Normalize and account for one PTY chunk.

    Strips ANSI sequences, updates the rolling tail, writes to the artifact
    log, and forwards to the streaming callback when enabled.
    """
    chunk = chunk.replace('\r\n', '\n').replace('\r', '\n')
    chunk = ansi_re.sub('', chunk)
    accumulator.append_output(chunk)
    artifact_log.write_stdout(chunk)
    if streaming and chunk_callback is not None:
        try:
            chunk_callback(chunk)
        except Exception:  # noqa: BLE001
            pass


def _drain_pty_output(
    proc: object,
    accumulator: _StreamAccumulator,
    artifact_log: _ShellArtifactLog,
    chunk_callback: Optional[Callable[[str], None]],
    streaming: bool,
    ansi_re: _re.Pattern[str],
    max_iterations: int = 20,
) -> None:
    """Read remaining PTY output after the main select loop exits.

    Bound by ``max_iterations`` and a short per-iteration select timeout so the
    drain cannot block indefinitely on an escaped descendant.
    """
    import select as _select

    for _ in range(max_iterations):
        try:
            r, _, _ = _select.select([proc.fd], [], [], 0.05)
            if not r:
                break
            chunk = proc.read(4096)
            _process_pty_chunk(chunk, accumulator, artifact_log, chunk_callback, streaming, ansi_re)
        except (EOFError, OSError, ValueError):
            break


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
                "The nsjail sandbox failed to set up. "
                "Check kernel namespace permissions, cgroup availability, or nsjail binary."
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


# Recognized nsjail setup failures after the launcher started (existing
# classifications only; ambiguous command output is never relabelled).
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
    logger.warning(
        "nsjail setup failure: type=%s mode=%s exit=%s stderr=%s artifact=%s",
        result.get("error_type"), mode, result.get("exit_code"),
        "present" if has_stderr else "empty", "yes" if has_artifact else "no",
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
    logger.error("nsjail: could not start %s: %s", launcher, detail)
    if launcher == "systemd-run":
        suggestion = (
            "The systemd-run scope wrapper could not be started, so the command did "
            "not run. Check that systemd-run is installed and executable and that a "
            "systemd user session is available, then restart the agent."
        )
    else:
        suggestion = (
            "The nsjail binary could not be started, so the command did not run. "
            "Check that nsjail is installed, on PATH and executable by the agent "
            "user, then restart the agent."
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
    logger.error("nsjail: %s", exc)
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


class ShellTools:
    """Shell tool handlers (subprocess + PTY) with run-scoped artifact logging."""

    def __init__(self, owner: BuiltinExecutor) -> None:
        self._owner = owner

    def _should_confirm(self, category: str) -> bool:
        """Decide whether a dangerous shell pattern requires confirmation.

        Uses ``shell_nsjail_confirm_mode`` and whether nsjail is active:
        - ``"always"`` (default): confirm all dangerous patterns regardless of category.
        - ``"adaptive"``: skip confirmation for ``network`` category patterns when
          nsjail network isolation is active (``allow_net = false``).
          All other categories (including ``resource``) still confirm.
        - ``"never"``: skip confirmation for all dangerous patterns when nsjail is active.

        Falls back to ``"always"`` behaviour when nsjail is not active (subprocess
        fallback) — the sandbox is not present, so all dangerous patterns must confirm.
        """
        if not self._owner._shell_nsjail_active:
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
        command = str(args.get("command", "")).strip()
        if not command:
            return with_execution(
                {"success": False, "output": "", "error": "No command provided.", "exit_code": -1},
                "refused",
            )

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
        """Dispatch to the configured shell backend (subprocess, pty, or nsjail)."""
        if not str(args.get("command", "")).strip():
            return with_execution(
                {"success": False, "output": "", "error": "No command provided.", "exit_code": -1},
                "refused",
            )
        if self._owner._shell_backend == "nsjail" and self._owner._shell_nsjail_active:
            result = self._run_shell_nsjail(args, caller_tag=caller_tag)
        elif self._owner._shell_backend == "pty" and sys.platform != "win32":
            result = self._run_shell_pty(args, caller_tag=caller_tag, chunk_callback=chunk_callback)
        else:
            result = self._run_shell_subprocess(args, caller_tag=caller_tag)
        # A sandbox setup failure means the command never ran.
        disposition = (
            "refused"
            if result.get("error_type")
            in ("nsjail_error", "nsjail_config_handoff", "nsjail_launch_failed")
            else "executed"
        )
        return with_execution(result, disposition)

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
            logger.warning("Built-in shell: cannot open artifact log: %s", exc)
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
                logger.warning(
                    "Built-in shell: cannot relocate artifact to %s: %s; "
                    "leaving in session_logs",
                    dest_dir,
                    exc,
                )
        else:
            logger.warning(
                "Built-in shell: results_dir unset — oversized artifact left in session_logs "
                "for backward compatibility"
            )

        logger.info("Built-in shell: full output (%d chars) saved to %s",
                    total_chars, path)
        _secrets = getattr(self._owner, '_vault_secrets', [])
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
            except OSError:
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
        delegates to ``_run_shell_subprocess`` with ``--config
        /proc/self/fd/N`` and that descriptor as the only extra inherited fd
        (reusing the same select() loop, output truncation, artifact logging,
        and error classification).  The descriptor is closed in a ``finally``
        block; no named launch file is created.  If the anonymous input cannot
        be prepared the call is refused without running the command anywhere.
        ``shell_nsjail_dump_config_on_error`` no longer writes a copy: no
        destination can be positively proven host-only, so the dump is
        skipped with a warning (fail closed).  The descriptor is never reopened.

        Falls back to ``_run_shell_subprocess`` if the nsjail binary is not
        found at runtime (e.g. binary removed after startup).
        """
        import shutil as _shutil

        if _shutil.which("nsjail") is None:
            logger.warning("nsjail binary not found at runtime — falling back to subprocess")
            self._owner._shell_nsjail_active = False
            return self._run_shell_subprocess(args, caller_tag=caller_tag)

        builder = self._owner._nsjail_builder
        if builder is None:
            logger.warning("nsjail builder not initialised — falling back to subprocess")
            return self._run_shell_subprocess(args, caller_tag=caller_tag)

        conv_id = self._owner.conversation_id or "default"
        command = str(args.get("command", "")).strip()
        timeout = int(args.get("timeout", self._owner.default_timeout))
        with self._owner._shell_env_lock:
            env_snapshot = dict(self._owner._shell_env)
        launch = builder.render(command, timeout, shell_env=env_snapshot)
        try:
            config_fd = open_config_fd(launch.config_text)
        except NsjailConfigHandoffError as exc:
            # Fail closed: no anonymous config input, so the command runs
            # neither in nsjail nor on the host.  No named-file fallback.
            return _config_handoff_refusal(exc)

        try:
            nsjail_cmd = launch.argv(config_fd)
            result = self._run_shell_subprocess(
                args, caller_tag=caller_tag, nsjail_cmd=nsjail_cmd,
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
                logger.warning("nsjail: failed to close config descriptor %d: %s", config_fd, exc)

    def _run_shell_subprocess(self, args: dict, caller_tag: str = "",
                              nsjail_cmd: Optional[list[str]] = None,
                              conv_id: str = "",
                              pass_fds: tuple[int, ...] = (),
                              config_path: str = "") -> dict:
        command = str(args.get("command", "")).strip()
        timeout = int(args.get("timeout", self._owner.default_timeout))
        logger.info("Built-in shell (subprocess) executing: %s", command[:120])
        _start = time.monotonic()

        # Open artifact log for incremental writing; kept only if output is large.
        _log_fh, _artifact_path = self._open_shell_log(caller_tag, conv_id=conv_id)
        artifact_log = _ShellArtifactLog(_log_fh, _artifact_path, self._owner.max_output)
        accumulator = _StreamAccumulator(self._owner.max_output)

        try:
            proc = _spawn(command, nsjail_cmd=nsjail_cmd, pass_fds=pass_fds)
        except OSError as exc:
            artifact_log.disable()
            if nsjail_cmd is not None:
                return _launcher_start_failure(nsjail_cmd, exc)
            err_text = str(exc)
            error_type = "command_not_found" if "No such file or directory" in err_text else "tool_timeout"
            suggestion = (
                "Check the command name or install the missing executable."
                if error_type == "command_not_found"
                else "Try the command again with a longer timeout."
            )
            return {
                "success": False,
                "output": "",
                "error": err_text,
                "exit_code": -1,
                "error_type": error_type,
                "recoverable": error_type == "tool_timeout",
                "suggestion": suggestion,
            }

        def _append_stdout(text: str) -> None:
            accumulator.append_stdout(text)
            artifact_log.write_stdout(text)

        # Startup state is tracked on the raw stream, independently of the
        # rolling output buffer and truncation.
        tracker = (
            ConfigLoadTracker(config_path)
            if nsjail_cmd is not None and config_path else None
        )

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
            nsjail_cmd is not None
            and not timed_out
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

    def _run_shell_pty(self, args: dict, caller_tag: str = "",
                       chunk_callback: Optional[Callable[[str], None]] = None) -> dict:
        """Run shell command inside a pseudo-terminal.

        Gives the child process a real TTY so isatty()==True, enabling:
        - line-buffered (real-time) output instead of 64 KB block buffering
        - ANSI colour codes from tools like git, pytest, npm
        - progress indicators that detect a terminal
        stdout and stderr are merged by the PTY line discipline (chronological
        order preserved).  Falls back to subprocess on import error.

        When chunk_callback is provided and self._owner._shell_streaming is True, each
        decoded text chunk is forwarded to the callback as it arrives.
        """
        conv_id = self._owner.conversation_id or "default"
        command = str(args.get("command", "")).strip()
        timeout = int(args.get("timeout", self._owner.default_timeout))
        logger.info("Built-in shell (pty) executing: %s", command[:120])
        streaming = self._owner._shell_streaming and chunk_callback is not None

        try:
            from ptyprocess import PtyProcessUnicode  # type: ignore[import]
        except ImportError:
            logger.warning("ptyprocess not available, falling back to subprocess")
            return self._run_shell_subprocess(args, caller_tag=caller_tag)

        import select as _select
        _ANSI_RE = _re.compile(r'\x1b\[[0-9;]*[mGKHF]|\x1b\].*?\x07')

        try:
            proc = PtyProcessUnicode.spawn(
                ['/bin/sh', '-c', command],
                dimensions=(self._owner._shell_pty_rows, self._owner._shell_pty_cols),
                echo=False,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("PTY spawn failed (%s), falling back to subprocess", exc)
            return self._run_shell_subprocess(args, caller_tag=caller_tag)

        import time as _time
        timed_out = False
        _start = _time.monotonic()
        deadline = _start + timeout

        accumulator = _StreamAccumulator(self._owner.max_output)
        _log_fh, _artifact_path = self._open_shell_log(caller_tag, conv_id=conv_id)
        artifact_log = _ShellArtifactLog(_log_fh, _artifact_path, self._owner.max_output)

        try:
            while proc.isalive():
                remaining = deadline - _time.monotonic()
                if remaining <= 0:
                    timed_out = True
                    break
                try:
                    ready, _, _ = _select.select([proc.fd], [], [], min(remaining, 0.25))
                except (OSError, ValueError):
                    break
                if not ready:
                    continue
                try:
                    chunk = proc.read(4096)
                except EOFError:
                    break
                _process_pty_chunk(
                    chunk, accumulator, artifact_log,
                    chunk_callback, streaming, _ANSI_RE,
                )

            # Drain remaining output after loop
            if not timed_out:
                _drain_pty_output(
                    proc, accumulator, artifact_log,
                    chunk_callback, streaming, _ANSI_RE,
                )
        finally:
            if timed_out:
                # On POSIX, signal the PTY child's process group so background
                # children that ignore SIGHUP also get terminated.
                if sys.platform != "win32":
                    try:
                        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                    except (OSError, ProcessLookupError):
                        pass
                proc.terminate(force=True)
            proc.close(force=False)

        elapsed_ms = (_time.monotonic() - _start) * 1000.0
        total_chars = accumulator.total_combined
        full_log_path = artifact_log.finalize(self, total_chars, caller_tag)

        output = accumulator.truncated_output()
        if full_log_path:
            output = output + f"\n[full output saved to: {full_log_path} — use file_read to view it]"

        exit_code = proc.exitstatus if not timed_out else -1
        # exitstatus is None if signalled; treat as failure
        if exit_code is None:
            exit_code = -1
        logger.info(
            "Built-in shell (pty) exit=%s combined=%d chars in %.0fms",
            exit_code, total_chars, elapsed_ms,
        )

        # PTY merges stderr into stdout, so pass the merged output as both
        # output and the classification error source.  _classify_exit handles
        # the success/error field split and timeout path uniformly with the
        # subprocess backend.
        return _classify_exit(
            exit_code, output, output if (exit_code != 0 and not timed_out) else "", elapsed_ms, full_log_path,
            timed_out=timed_out, timeout=timeout, is_nsjail_error=False,
        )
