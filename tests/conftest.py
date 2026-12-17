"""
Shared pytest fixtures for the smallpieclaw test suite.
"""

from __future__ import annotations

import dataclasses
import json
import os
import re
import sys
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from config_schema import AgentConfig, ExecutorPaths

# Ensure the project root is importable
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


# ---------------------------------------------------------------------------
# Config fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def minimal_config() -> dict:
    """Minimal valid configuration dict (raw TOML-like structure)."""
    return {
        "telegram": {
            "bot_token": "123456:ABC-DEF",
            "allowed_user_ids": [12345],
            "security_mode": "allowlist",
        },
        "agent": {
            "max_iterations": 8,
            "scheduled_max_iterations": 100,
            "tool_timeout": 10,
            "max_output_size": 4000,
            "top_tools": 3,
            "compaction_threshold_tokens": 60000,
        },
        "models": [
            {
                "name": "test-model",
                "provider": "openai",
                "model": "gpt-4o-mini",
                "api_key": "sk-test-key",
                "base_url": "https://api.openai.com/v1",
            }
        ],
        "paths": {},
    }


# ---------------------------------------------------------------------------
# LLM mock fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def mock_llm_response():
    """Factory fixture returning a mock LLM that responds with given JSON."""
    def _factory(response_json: dict | str):
        if isinstance(response_json, dict):
            response_json = json.dumps(response_json)
        mock = MagicMock()
        mock.chat.return_value = response_json
        mock.embed.return_value = [0.1] * 128
        return mock
    return _factory


@pytest.fixture
def finish_response():
    """A standard finish action JSON string."""
    return json.dumps({"action": "finish", "result": "Task completed successfully."})


@pytest.fixture
def shell_response():
    """A standard shell tool call JSON string."""
    return json.dumps({
        "action": "tool",
        "tool": "shell",
        "args": {"command": "echo hello"},
        "thought": "I need to run a command.",
    })


# ---------------------------------------------------------------------------
# Subprocess/tool mock fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def mock_subprocess():
    """Patch subprocess.run to return a controlled result."""
    with patch("subprocess.run") as mock_run:
        result = MagicMock()
        result.returncode = 0
        result.stdout = "mock output"
        result.stderr = ""
        mock_run.return_value = result
        yield mock_run


# ---------------------------------------------------------------------------
# Agent controller factory
# ---------------------------------------------------------------------------

@pytest.fixture
def make_agent_controller():
    """Factory fixture returning an AgentController with default typed config.

    Builds the required ``AgentConfig`` and ``ExecutorPaths`` bundles, then
    constructs ``AgentController`` with MagicMock collaborators by default.
    Tests can override the config bundles or any explicit collaborator kwarg::

        ctrl = make_agent_controller(llm=my_llm, depth=1)
        ctrl = make_agent_controller(
            agent_cfg=AgentConfig(max_iterations=3),
            paths=ExecutorPaths(tmp_dir=str(tmp_path)),
        )
    """
    from agent_controller import AgentController

    def _factory(**kwargs):
        agent_cfg = kwargs.pop("agent_cfg", AgentConfig())
        paths = kwargs.pop("paths", ExecutorPaths())
        kwargs.setdefault("llm", MagicMock())
        kwargs.setdefault("tool_index", MagicMock())
        kwargs.setdefault("memory", MagicMock())
        return AgentController(agent_cfg=agent_cfg, paths=paths, **kwargs)

    return _factory


# ---------------------------------------------------------------------------
# Builtin executor factory
# ---------------------------------------------------------------------------

@pytest.fixture
def make_builtin_executor(tmp_path):
    """Factory fixture returning a BuiltinExecutor with default typed config.

    Builds the required ``AgentConfig`` and ``ExecutorPaths`` bundles, then
    constructs ``BuiltinExecutor`` with MagicMock collaborators by default.
    Tests can override the config bundles or any explicit collaborator kwarg::

        ex = make_builtin_executor()
        ex = make_builtin_executor(
            agent_cfg=AgentConfig(tool_timeout=30, max_output_size=50),
            paths=ExecutorPaths(data_dir=str(tmp_path)),
            sub_agent_factory=my_factory,
        )

    For convenience, old flat ``BuiltinExecutor`` kwargs are translated into
    the appropriate config/path bundle fields so existing tests need only
    change the constructor name. Recognised legacy kwargs:

    * ``default_timeout`` -> ``agent_cfg.tool_timeout``
    * ``max_output`` -> ``agent_cfg.max_output_size``
    * ``shell_backend``, ``shell_pty_cols``, ``shell_pty_rows``,
      ``shell_streaming``, ``shell_nsjail_confirm_mode``,
      ``shell_nsjail_memory_mb``, ``shell_nsjail_pids_max``,
      ``shell_nsjail_cpu_percent``, ``shell_nsjail_dump_config_on_error``,
      ``allow_net``, ``nsjail_dns_nameserver`` (``dns_nameserver``),
      ``max_subagents``, ``subagent_result_timeout``, ``agent_name`` ->
      matching ``AgentConfig`` fields.
    * ``data_dir``, ``state_home``, ``workspace_dir``, ``tmp_dir``,
      ``skills_dir``, ``vault_path``, ``log_store_path``,
      ``nsjail_session_tmpdir``, ``nsjail_trusted_dirs_path``,
      ``nsjail_agent_dir``, ``vault_secrets`` -> matching ``ExecutorPaths``
      fields.
    """
    from builtin_executor import BuiltinExecutor

    # AgentConfig fields the fixture can translate from legacy kwargs.
    _AGENT_FIELDS: set[str] = {
        "agent_name", "max_iterations", "scheduled_max_iterations",
        "tool_timeout", "max_output_size", "top_tools", "ctx_max_tokens",
        "compaction_threshold_tokens", "required_output_cap_tokens",
        "max_subagents", "subagent_result_timeout", "long_run_warn_minutes",
        "default_model", "background_model",
        "fallback_models", "shell_backend", "shell_pty_cols",
        "shell_pty_rows", "shell_streaming", "shell_nsjail_confirm_mode",
        "shell_nsjail_memory_mb", "shell_nsjail_pids_max",
        "shell_nsjail_cpu_percent", "shell_nsjail_dump_config_on_error",
        "allow_net", "dns_nameserver", "session_logs_retention_days",
        "creativity_mode", "plan_max_iterations", "inactivity_warn_minutes",
    }
    # Legacy kwarg aliases for AgentConfig fields.
    _AGENT_ALIASES: dict[str, str] = {
        "default_timeout": "tool_timeout",
        "max_output": "max_output_size",
        "nsjail_dns_nameserver": "dns_nameserver",
    }
    # ExecutorPaths fields the fixture can translate from legacy kwargs.
    _PATHS_FIELDS: set[str] = {
        "tmp_dir", "downloads_dir", "workspace_dir", "log_file",
        "log_backup_count", "data_dir", "state_home", "skills_dir",
        "vault_path", "log_store_path", "nsjail_session_tmpdir",
        "nsjail_trusted_dirs_path", "nsjail_agent_dir", "vault_secrets", "secret_registry",
    }
    # Collaborators passed straight through to BuiltinExecutor.
    _COLLABORATORS: set[str] = {
        "scheduler", "sub_agent_factory", "memory", "working", "results",
        "notify_html_fn", "context_monitor", "path_policy",
    }

    def _factory(**kwargs):
        agent_cfg = kwargs.pop("agent_cfg", None)
        paths = kwargs.pop("paths", None)

        agent_overrides: dict[str, Any] = {}
        paths_overrides: dict[str, Any] = {}
        collaborators: dict[str, Any] = {}

        for key, value in list(kwargs.items()):
            if key in _COLLABORATORS:
                collaborators[key] = kwargs.pop(key)
            elif key in _AGENT_ALIASES:
                agent_overrides[_AGENT_ALIASES[key]] = kwargs.pop(key)
            elif key in _AGENT_FIELDS:
                agent_overrides[key] = kwargs.pop(key)
            elif key in _PATHS_FIELDS:
                paths_overrides[key] = kwargs.pop(key)
            # else: leave in kwargs so BuiltinExecutor can raise if truly unknown

        if agent_cfg is None:
            agent_cfg = AgentConfig(**agent_overrides)
        elif agent_overrides:
            raise TypeError(
                "Cannot pass both agent_cfg= and legacy agent config kwargs "
                f"({set(agent_overrides)!r}) to make_builtin_executor."
            )

        if paths is None:
            defaults = ExecutorPaths(
                data_dir=str(tmp_path),
                state_home=str(tmp_path / "state"),
                workspace_dir=str(tmp_path / "workspace"),
                tmp_dir=str(tmp_path / "tmp"),
            )
            merged = {}
            for field in dataclasses.fields(ExecutorPaths):
                name = field.name
                merged[name] = paths_overrides.get(name, getattr(defaults, name))
            paths = ExecutorPaths(**merged)
        elif paths_overrides:
            raise TypeError(
                "Cannot pass both paths= and legacy path kwargs "
                f"({set(paths_overrides)!r}) to make_builtin_executor."
            )

        if kwargs:
            raise TypeError(f"Unrecognised make_builtin_executor kwargs: {set(kwargs)!r}")

        collaborators.setdefault("scheduler", None)
        collaborators.setdefault("sub_agent_factory", None)
        collaborators.setdefault("memory", None)
        collaborators.setdefault("working", None)
        collaborators.setdefault("results", None)
        collaborators.setdefault("notify_html_fn", None)
        collaborators.setdefault("context_monitor", None)
        return BuiltinExecutor(agent_cfg=agent_cfg, paths=paths, **collaborators)

    return _factory


# ---------------------------------------------------------------------------
# Temp directory fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def tmp_xdg(tmp_path, monkeypatch):
    """Override all XDG env vars to tmp_path subdirs. Tests never touch real home.

    XDG_RUNTIME_DIR itself is pre-created, mirroring systemd-logind's real-world
    guarantee — only the agent-scoped subdirectory under it is created lazily.
    """
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    runtime_dir = tmp_path / "runtime"
    runtime_dir.mkdir()
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime_dir))
    return tmp_path


# Fixed program run by FakeNsjail in place of the jail.  It receives only a
# JSON behaviour spec chosen by the fake (never tool-provided command text).
_FAKE_JAIL_PROGRAM = """
import json, subprocess, sys, time
spec = json.loads(sys.argv[1])
if spec["writer"]:
    subprocess.Popen([sys.executable, "-I", "-c",
        "import sys, time\\nfor _ in range(100):\\n"
        "    with open(sys.argv[1], 'a') as f: f.write('x\\\\n')\\n"
        "    time.sleep(0.2)", spec["writer"]])
if spec["escapee"]:
    subprocess.Popen([sys.executable, "-I", "-c",
        "import os, sys, time; os.setsid(); time.sleep(float(sys.argv[1]))",
        str(spec["escapee"])])
sys.stdout.buffer.write(spec["out"].encode()); sys.stdout.flush()
sys.stderr.buffer.write(spec["err"].encode()); sys.stderr.flush()
time.sleep(spec["sleep"])
sys.exit(spec["rc"])
"""

_PAD = "padding " * 30 + "\n"

# Exact benign commands used by the tests -> simulated (stdout, stderr, rc, sleep).
_FAKE_JAIL_BEHAVIOURS: dict[str, tuple[str, str, int, float]] = {
    "echo hello": ("hello\n", "", 0, 0),
    "echo hi": ("hi\n", "", 0, 0),
    "echo small": ("small\n", "", 0, 0),
    "echo timed": ("timed\n", "", 0, 0),
    "exit 42": ("", "", 42, 0),
    "sleep 10": ("", "", 0, 10),
    "sleep 30": ("", "", 0, 30),
    "echo before_timeout; sleep 30": ("before_timeout\n", "", 0, 30),
    "echo out_before_timeout; echo err_before_timeout >&2; sleep 30":
        ("out_before_timeout\n", "err_before_timeout\n", 0, 30),
    "rm -rf /tmp/does_not_exist_xyz && echo ok_confirm": ("ok_confirm\n", "", 0, 0),
    'for i in $(seq 1 40); do echo "line$i"; done':
        ("".join(f"line{i}\n" for i in range(1, 41)), "", 0, 0),
    "cat /nonexistent_file_xyz_12345.txt":
        ("", "cat: /nonexistent_file_xyz_12345.txt: No such file or directory\n", 1, 0),
    "ls /nonexistent_path_xyz_that_does_not_exist":
        ("", "ls: /nonexistent_path_xyz_that_does_not_exist: No such file or directory\n", 1, 0),
    "nonexistent_command_xyz_12345":
        ("", "/bin/sh: nonexistent_command_xyz_12345: command not found\n", 127, 0),
    "python3 -c \"for i in range(50): print(f'line{i}')\"":
        ("".join(f"line{i}\n" for i in range(50)), "", 0, 0),
    "python3 -c \"import sys; print('out'); sys.stderr.write('warn\\n')\"":
        ("out\n", "warn\n", 0, 0),
    "python3 -c \"import sys; sys.stderr.write('\u4e2d' * 6000)\"": ("", "\u4e2d" * 6000, 0, 0),
    "python3 -c \"import sys; sys.stderr.write('e'*300)\"": ("", "e" * 300, 0, 0),
    "python3 -c \"import sys; sys.stderr.write('e'*600)\"": ("", "e" * 600, 0, 0),
    "python3 -c \"import sys; sys.stdout.write('\u20ac' * 6000)\"": ("\u20ac" * 6000, "", 0, 0),
    "python3 -c \"print('x'*200)\"": ("x" * 200 + "\n", "", 0, 0),
    "python3 -c \"print('supersecret ' * 20)\"": ("supersecret " * 20 + "\n", "", 0, 0),
    "echo pin=1234": ("pin=1234\n", "", 0, 0),
    "python3 -c \"print('pin=1234 ' * 20)\"": ("pin=1234 " * 20 + "\n", "", 0, 0),
}


def _py_print_command(printed: str) -> str:
    """Return the ``python3 -c`` command the tests build to print *printed*."""
    return "python3 -c " + json.dumps(f"print({printed!r}); print('padding ' * 30)")


for _printed in (r"token=ab12\x22ba21", "{'token': 'abc\\'def\"ghi'}"):
    _FAKE_JAIL_BEHAVIOURS[_py_print_command(_printed)] = (_printed + "\n" + _PAD, "", 0, 0)

_TOKEN_PRINT = re.compile(r"python3 -c \"print\('(token=[A-Za-z0-9%-]+)'\); print\('padding ' \* 30\)\"")
_FORBIDDEN_CAT = re.compile(r"cat (/\S+/forbidden\.txt)")
_ALIVE_WRITER = re.compile(
    r"\(for i in \$\(seq 1 100\); do echo x >> (/\S+/alive\.txt); sleep 0\.2; done\) & sleep 30")
_SETSID_ESCAPEE = re.compile(
    r"python3 -c \"import os, time; os\.setsid\(\); time\.sleep\((\d+)\)\" &( echo parent_done)?")


class FakeNsjailUnknownCommand(AssertionError):
    """Raised when a test sends FakeNsjail a command it does not simulate."""


def _fake_jail_spec(command: str) -> dict | None:
    """Map a known benign test command to a fixed behaviour spec, else ``None``."""
    spec = {"out": "", "err": "", "rc": 0, "sleep": 0, "writer": None, "escapee": None}
    if command in _FAKE_JAIL_BEHAVIOURS:
        out, err, rc, sleep = _FAKE_JAIL_BEHAVIOURS[command]
        return {**spec, "out": out, "err": err, "rc": rc, "sleep": sleep}
    if m := _TOKEN_PRINT.fullmatch(command):
        return {**spec, "out": m.group(1) + "\n" + _PAD}
    if m := _FORBIDDEN_CAT.fullmatch(command):
        return {**spec, "err": f"cat: {m.group(1)}: Permission denied\n", "rc": 1}
    if m := _ALIVE_WRITER.fullmatch(command):
        return {**spec, "writer": m.group(1), "sleep": 30}
    if m := _SETSID_ESCAPEE.fullmatch(command):
        return {**spec, "escapee": int(m.group(1)), "out": "parent_done\n" if m.group(2) else ""}
    return None


class FakeNsjail:
    """Stand-in for the nsjail binary at the host boundaries.

    Substitutes ``sys.platform`` (Linux), ``shutil.which`` (``nsjail`` on PATH),
    ``os.memfd_create`` (an ordinary owner-only temp file) and the launcher's
    ``subprocess.Popen``.  The fake launcher reads the rendered config from
    the passed descriptor, maps the command to a fixed simulated behaviour
    (:data:`_FAKE_JAIL_BEHAVIOURS` and a few path-parameterised patterns) and
    runs :data:`_FAKE_JAIL_PROGRAM` with that spec, so the launcher pipeline
    (streams, truncation, artifacts, timeouts, classification) is exercised.
    The command text itself is never interpreted on the host: an unknown
    command is recorded in ``rejected`` and raises
    :class:`FakeNsjailUnknownCommand` without spawning anything.
    """

    def __init__(self, tmp_path, monkeypatch) -> None:
        import subprocess as _subprocess

        self._tmp_path = tmp_path
        self._real_popen = _subprocess.Popen
        self._fd_count = 0
        self.on_path = True
        self.launches: list[list[str]] = []
        self.commands: list[str] = []
        self.rejected: list[str] = []
        monkeypatch.setattr(sys, "platform", "linux")
        monkeypatch.setattr("shutil.which", self._which)
        monkeypatch.setattr(os, "memfd_create", self._memfd, raising=False)
        monkeypatch.setattr("builtin_tools.shell.subprocess.Popen", self._popen)

    def _which(self, name, *_a, **_k):
        return "/usr/bin/nsjail" if name == "nsjail" and self.on_path else None

    def _memfd(self, _name, _flags=0):
        self._fd_count += 1
        path = self._tmp_path / f"fake-memfd-{self._fd_count}"
        return os.open(path, os.O_RDWR | os.O_CREAT | os.O_TRUNC, 0o600)

    def _popen(self, argv, **kwargs):
        pass_fds = kwargs.pop("pass_fds", ())
        config = os.pread(pass_fds[0], 1 << 20, 0).decode("utf-8")
        args = [line.strip()[len("arg: "):] for line in config.splitlines()
                if line.strip().startswith("arg: ")]
        command = json.loads(args[-1])
        spec = _fake_jail_spec(command)
        if spec is None:
            self.rejected.append(command)
            raise FakeNsjailUnknownCommand(f"FakeNsjail does not simulate command {command!r}")
        self.launches.append(list(argv))
        self.commands.append(command)
        kwargs["shell"] = False
        return self._real_popen(
            [sys.executable, "-I", "-c", _FAKE_JAIL_PROGRAM, json.dumps(spec)], **kwargs)


@pytest.fixture
def fake_nsjail(tmp_path, monkeypatch) -> FakeNsjail:
    """Install :class:`FakeNsjail` for the test."""
    return FakeNsjail(tmp_path, monkeypatch)


@pytest.fixture
def jailed_executor(make_builtin_executor, fake_nsjail, tmp_path):
    """``make_builtin_executor`` variant whose shell is startup-ready under FakeNsjail.

    Accepts the same kwargs; fills in a real frozen ``PathPolicy`` and existing
    temp/session directories unless the caller supplies them.
    """
    from path_policy import PathPolicy

    assert fake_nsjail.on_path, "jailed_executor needs nsjail on the stand-in PATH"

    def _policy() -> PathPolicy:
        root = tmp_path / "pp"
        dirs = {name: root / name for name in ("workspace", "downloads", "skills", "results",
                                                "data", "state", "config")}
        for d in dirs.values():
            d.mkdir(parents=True, exist_ok=True)
        vault = root / "vault.toml"
        config = dirs["config"] / "config.toml"
        vault.write_text("\n")
        config.write_text("\n")
        return PathPolicy.create(
            agent_name="test-agent", workspace_dir=str(dirs["workspace"]),
            downloads_dir=str(dirs["downloads"]), tmp_dir="/tmp/test-agent",
            skills_dir=str(dirs["skills"]), results_dir=str(dirs["results"]),
            data_home=str(dirs["data"]), state_home=str(dirs["state"]),
            config_home=str(dirs["config"]), vault_path=str(vault),
            config_path=str(config),
        )

    def _factory(**kwargs):
        kwargs.setdefault("path_policy", _policy())
        if "paths" not in kwargs:
            tmp_dir = tmp_path / "jail-tmp"
            session = tmp_path / "jail-session"
            tmp_dir.mkdir(exist_ok=True)
            session.mkdir(exist_ok=True)
            kwargs.setdefault("tmp_dir", str(tmp_dir))
            kwargs.setdefault("nsjail_session_tmpdir", str(session))
        executor = make_builtin_executor(**kwargs)
        assert executor.shell_startup_ready, executor.shell_unavailable_reason
        return executor

    return _factory


@pytest.fixture
def live_store(tmp_path, make_builtin_executor):
    """A real dual-sink logging setup whose store the log tools read back (task 10.2)."""
    import logging

    import structlog

    import agent_logging
    from config_schema import ExecutorPaths

    root = logging.getLogger()
    saved_handlers, saved_level = root.handlers[:], root.level
    db_path = agent_logging.setup_logging(str(tmp_path / "agent.log"))
    ex = make_builtin_executor(paths=ExecutorPaths(log_store_path=db_path))
    try:
        yield ex, db_path
    finally:
        agent_logging.shutdown_log_store()
        for handler in root.handlers[:]:
            root.removeHandler(handler)
        for handler in saved_handlers:
            root.addHandler(handler)
        root.setLevel(saved_level)
        structlog.reset_defaults()
