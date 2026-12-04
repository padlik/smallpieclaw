"""Anonymous per-call config handoff for nsjail.

The rendered nsjail config is written into a Linux anonymous memory file
(``memfd_create``) and passed to nsjail as an inherited descriptor read via
``--config /proc/self/fd/N``.  No named launch file exists, so no jail mount
can expose one.  nsjail closes inherited descriptors other than stdio before
running the jailed command, so the descriptor does not reach it.

The descriptor is created close-on-exec; the launcher passes it explicitly
(``pass_fds``) to the nsjail process only, and owns closing it.  There is no
named-file fallback: when anonymous input is unavailable the call fails with
:class:`NsjailConfigHandoffError`.  Compatible with Python 3.9.
"""

from __future__ import annotations

import fcntl
import os
import re

from exceptions import SecurityError

# Linux values; the named constants are absent off-Linux (and
# fcntl.F_DUPFD_CLOEXEC on some older Python builds).
MFD_CLOEXEC = getattr(os, "MFD_CLOEXEC", 0x0001)
F_DUPFD_CLOEXEC = getattr(fcntl, "F_DUPFD_CLOEXEC", 1030)

_MEMFD_NAME = "nsjail-config"


def _above_stdio(fd: int) -> int:
    """Return *fd*, moved to the lowest free slot >= 3 if it is a stdio slot.

    When the agent runs with a closed stdin/stdout/stderr, ``memfd_create``
    can return 0-2; the launcher must never hand the config over in place of
    the command's stdio.  The original descriptor is closed either way.
    """
    if fd >= 3:
        return fd
    # Keep ownership of any duplicate until the original has been closed.
    moved = None
    try:
        moved = fcntl.fcntl(fd, F_DUPFD_CLOEXEC, 3)
    finally:
        try:
            os.close(fd)
        except OSError:
            if moved is not None:
                os.close(moved)
            raise
    return moved


class NsjailConfigHandoffError(SecurityError):
    """Raised when anonymous nsjail config input cannot be prepared.

    The command must not run, in nsjail or on the host.
    """


def open_config_fd(config_text: str) -> int:
    """Return a close-on-exec anonymous descriptor holding *config_text*.

    The caller owns the returned descriptor and must close it.  On any
    failure the descriptor (if created) is closed before raising.

    Raises:
        NsjailConfigHandoffError: when anonymous input is unavailable or
            cannot be completely written.
    """
    memfd_create = getattr(os, "memfd_create", None)
    if memfd_create is None:
        raise NsjailConfigHandoffError(
            "nsjail config handoff unavailable: anonymous config input requires "
            "Linux memfd_create; the command was not run"
        )
    try:
        fd = memfd_create(_MEMFD_NAME, MFD_CLOEXEC)
    except OSError as exc:
        raise NsjailConfigHandoffError(
            f"nsjail config handoff failed: cannot create anonymous config input "
            f"({exc}); the command was not run"
        ) from exc
    try:
        fd = _above_stdio(fd)
    except OSError as exc:
        raise NsjailConfigHandoffError(
            f"nsjail config handoff failed: cannot place anonymous config input "
            f"above stdio ({exc}); the command was not run"
        ) from exc
    try:
        data = memoryview(config_text.encode("utf-8"))
        while data:
            written = os.write(fd, data)
            if written <= 0:
                raise OSError("short write to anonymous config input")
            data = data[written:]
    except BaseException as exc:
        os.close(fd)
        if isinstance(exc, OSError):
            raise NsjailConfigHandoffError(
                f"nsjail config handoff failed: cannot write anonymous config input "
                f"({exc}); the command was not run"
            ) from exc
        raise
    return fd


# Upstream nsjail log line (logs.cc logMsg) for the fatal config-load exit in
# cmdline::parseArgs, identical in shape for 2.9 and 3.x:
#   2.9: LOG_F("Couldn't parse configuration from '%s' file", optarg)
#   3.x: LOG_F("Couldn't parse configuration from %s file", QC(optarg))
#        where QC() == std::quoted(path, '\'') -> '<path>' for /proc/self/fd/N
# Format: "[F][<time>][<pid>] <function>():<line> <message>" (no colour codes
# when stderr is not a TTY).  nsjail exits 0xff right after logging it.
_FATAL_CONFIG_RE = re.compile(
    r"^\[F\]\[[^\]]*\]\[\d+\] .*parseArgs.*\(\):\d+ "
    r"Couldn't parse configuration from (?P<path>'[^']*') file$"
)
# cmdline::logParams' first INFO line, logged only after the config loaded
# and before any sandbox setup or command start: "[I][<time>] Mode: ...".
_STARTUP_RE = re.compile(r"^\[I\]\[[^\]]*\] Mode: ")

NSJAIL_CONFIG_LOAD_EXIT = 0xFF


class ConfigLoadTracker:
    """Streaming startup state for one nsjail launch's stderr.

    Fed incrementally (independent of any output truncation).  It latches
    ``started`` at nsjail's first post-config startup line; after that,
    nothing can be attributed to config loading because the command may
    write to the same stream.  Before that point only nsjail (and the
    ``systemd-run --scope`` preamble) write to stderr, so the exact upstream
    fatal line naming this launch's quoted ``/proc/self/fd/N`` latches
    ``config_load_failed``. Oversized lines are discarded through their
    newline without suppressing later complete diagnostics.
    """

    MAX_LINE = 8192

    def __init__(self, config_path: str) -> None:
        """Track stderr for the launch reading its config from *config_path*."""
        self._expected = "'" + config_path + "'"
        self._partial = ""
        self.started = False
        self.config_load_failed = False
        self._discard_line = False

    def feed(self, text: str) -> None:
        """Consume a stderr chunk (may split lines arbitrarily)."""
        if self.started or self.config_load_failed:
            return
        if self._discard_line:
            _, newline, text = text.partition("\n")
            if not newline:
                return
            self._discard_line = False
        buf = self._partial + text
        *lines, self._partial = buf.split("\n")
        for line in lines:
            if len(line) <= self.MAX_LINE:
                self._observe(line)
            if self.started or self.config_load_failed:
                self._partial = ""
                return
        if len(self._partial) > self.MAX_LINE:
            self._discard_line = True
            self._partial = ""

    def _observe(self, line: str) -> None:
        if _STARTUP_RE.match(line):
            self.started = True
        else:
            match = _FATAL_CONFIG_RE.match(line)
            if match is not None and match.group("path") == self._expected:
                self.config_load_failed = True
