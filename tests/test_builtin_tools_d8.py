"""Task 9.9: per-site D8 tests for handled built-in tool failures (synthetic data)."""

from __future__ import annotations

import os
import sqlite3
from unittest.mock import MagicMock, patch

import pytest
from structlog.testing import capture_logs

from builtin_tools import context_io, shell
from builtin_tools import secrets_log
from config_schema import ExecutorPaths
from tests.test_log_detail import _insert_records


def _one(logs: list[dict], event: str) -> dict:
    matches = [r for r in logs if r.get("event") == event]
    assert len(matches) == 1, [r.get("event") for r in logs]
    return matches[0]


def _failing_conn(error: Exception) -> MagicMock:
    conn = MagicMock()

    def execute(sql: str, *_args):
        if sql.lstrip().upper().startswith("PRAGMA"):
            return MagicMock()
        raise error

    conn.execute.side_effect = execute
    conn.close.side_effect = sqlite3.Error("synthetic close")
    return conn


# ---- context_io ----

def test_context_save_failure(tmp_path) -> None:
    with patch("memory_store._atomic_save_json", side_effect=OSError("synthetic save")), \
            capture_logs() as logs:
        context_io._save_context("job-a", MagicMock(), str(tmp_path))
    record = _one(logs, "Failed to save context")
    assert (record["error_type"], record["err"], record["context_key"]) == ("OSError", "synthetic save", "job-a")


def test_context_load_failure(tmp_path) -> None:
    path = context_io._context_path("job-b", str(tmp_path))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        fh.write("{not json")
    with capture_logs() as logs:
        context_io._load_context("job-b", str(tmp_path))
    record = _one(logs, "Context file corrupted; starting fresh")
    assert (record["error_type"], record["context_key"]) == ("JSONDecodeError", "job-b")


# ---- log_query / log_detail ----

@pytest.mark.parametrize("tool", ["log_query", "log_detail"])
def test_log_store_open_failure(tool, make_builtin_executor, tmp_path) -> None:
    ex = make_builtin_executor(paths=ExecutorPaths(log_store_path=str(tmp_path / "s.sqlite")))
    with patch.object(secrets_log, "connect_store", side_effect=sqlite3.OperationalError("synthetic open")), \
            capture_logs() as logs:
        ex.execute(tool, {"id": 1} if tool == "log_detail" else {"trace": "*"})
    record = _one(logs, "Log store could not be opened")
    assert (record["error_type"], record["err"], record["tool"]) == ("OperationalError", "synthetic open", tool)


@pytest.mark.parametrize("tool", ["log_query", "log_detail"])
def test_log_store_query_failure(tool, make_builtin_executor, tmp_path) -> None:
    ex = make_builtin_executor(paths=ExecutorPaths(log_store_path=str(tmp_path / "s.sqlite")))
    conn = _failing_conn(sqlite3.OperationalError("synthetic query"))
    with patch.object(secrets_log, "connect_store", return_value=conn), capture_logs() as logs:
        ex.execute(tool, {"id": 1} if tool == "log_detail" else {"trace": "*"})
    record = _one(logs, "Log store query failed")
    assert (record["error_type"], record["err"], record["tool"]) == ("OperationalError", "synthetic query", tool)


@pytest.mark.parametrize("tool", ["log_query", "log_detail"])
def test_log_store_close_failure(tool, make_builtin_executor, tmp_path) -> None:
    ex = make_builtin_executor(paths=ExecutorPaths(log_store_path=str(tmp_path / "s.sqlite")))
    conn = _failing_conn(sqlite3.OperationalError("synthetic query"))
    with patch.object(secrets_log, "connect_store", return_value=conn), capture_logs() as logs:
        ex.execute(tool, {"id": 1} if tool == "log_detail" else {"trace": "*"})
    record = _one(logs, "Log store close failed")
    assert (record["error_type"], record["log_level"]) == ("Error", "debug")


def _oversized(make_builtin_executor, tmp_path):
    store = str(tmp_path / "d.sqlite")
    _insert_records(store, [{"ts": "2026-07-05T10:00:00", "level": "error", "trace": "r-0000abcd",
                             "event_type": "TOOL_FAILED", "tool": "shell", "err": "E" * 70000}])
    return make_builtin_executor(paths=ExecutorPaths(log_store_path=store, results_dir=str(tmp_path / "r")))


def test_log_detail_dump_directory_failure(make_builtin_executor, tmp_path) -> None:
    ex = _oversized(make_builtin_executor, tmp_path)
    with patch.object(secrets_log.os, "makedirs", side_effect=OSError("synthetic mkdir")), \
            capture_logs() as logs:
        ex.execute("log_detail", {"id": 1})
    record = _one(logs, "log_detail dump directory could not be created")
    assert (record["error_type"], record["err"]) == ("OSError", "synthetic mkdir")


def test_log_detail_dump_write_failure(make_builtin_executor, tmp_path) -> None:
    ex = _oversized(make_builtin_executor, tmp_path)
    with patch.object(secrets_log.tempfile, "mkstemp", side_effect=OSError("synthetic write")), \
            capture_logs() as logs:
        ex.execute("log_detail", {"id": 1})
    record = _one(logs, "log_detail dump could not be written")
    assert (record["error_type"], record["err"]) == ("OSError", "synthetic write")


# ---- shell ----

def test_artifact_write_failure_disables_log(tmp_path) -> None:
    fh = MagicMock()
    fh.write.side_effect = OSError("synthetic write")
    artifact = shell._ShellArtifactLog(fh, str(tmp_path / "a.log"), 10)
    with capture_logs() as logs:
        artifact.write_stdout("x")
    record = _one(logs, "Shell artifact log write failed; artifact disabled")
    assert (record["error_type"], record["err"]) == ("OSError", "synthetic write")


def test_artifact_open_failure(make_builtin_executor) -> None:
    ex = make_builtin_executor()
    with patch.object(shell.os, "makedirs", side_effect=OSError("synthetic mkdir")), capture_logs() as logs:
        assert ex._shell._open_shell_log(conv_id="c") == (None, None)
    record = _one(logs, "Shell artifact log could not be opened")
    assert (record["error_type"], record["err"]) == ("OSError", "synthetic mkdir")


def _artifact(tmp_path) -> str:
    path = tmp_path / "shell-x.log"
    path.write_text("output")
    return str(path)


def test_artifact_relocate_failure(make_builtin_executor, tmp_path) -> None:
    ex = make_builtin_executor(max_output=1, paths=ExecutorPaths(results_dir=str(tmp_path / "r")))
    with patch.object(shell.os, "replace", side_effect=OSError("synthetic replace")), \
            patch.object(shell, "masking_needles", return_value=()), capture_logs() as logs:
        ex._shell._finalize_shell_log(None, _artifact(tmp_path), 100)
    record = _one(logs, "Shell artifact could not be relocated; left in session_logs")
    assert (record["error_type"], record["err"]) == ("OSError", "synthetic replace")


def test_artifact_redaction_rewrite_failure(make_builtin_executor, tmp_path) -> None:
    ex = make_builtin_executor(max_output=1, paths=ExecutorPaths(results_dir=""))
    real_open = open

    def fail_tmp(path, *a, **k):
        if str(path).endswith(".tmp"):
            raise OSError("synthetic rewrite")
        return real_open(path, *a, **k)

    with patch.object(shell, "masking_needles", return_value=("synthetic-needle",)), \
            patch("builtins.open", side_effect=fail_tmp), capture_logs() as logs:
        ex._shell._finalize_shell_log(None, _artifact(tmp_path), 100)
    record = _one(logs, "Shell artifact redaction rewrite failed; artifact kept without file-level redaction")
    assert (record["error_type"], record["err"]) == ("OSError", "synthetic rewrite")


def test_prep_refusal_is_class_only() -> None:
    with capture_logs() as logs:
        shell._prep_refusal("render", ValueError("/secret/config/path"))
    record = _one(logs, "nsjail launch preparation failed")
    assert (record["error_type"], record["step"], record["log_level"]) == ("ValueError", "render", "error")
    assert "/secret/config/path" not in repr(record)


def test_launcher_start_failure_is_sanitized() -> None:
    exc = FileNotFoundError(2, "No such file or directory", "/opt/argv/nsjail-path")
    with capture_logs() as logs:
        shell._launcher_start_failure(["nsjail", "--config"], exc)
    record = _one(logs, "nsjail launcher could not start")
    assert (record["error_type"], record["launcher"]) == ("FileNotFoundError", "nsjail")
    assert record["detail"] == "ENOENT (2): No such file or directory"
    assert "/opt/argv" not in repr(record)


def test_config_handoff_refusal() -> None:
    exc = shell.NsjailConfigHandoffError("synthetic handoff")
    with capture_logs() as logs:
        shell._config_handoff_refusal(exc)
    record = _one(logs, "nsjail config handoff failed")
    assert (record["error_type"], record["err"], record["log_level"]) == (
        "NsjailConfigHandoffError", "synthetic handoff", "error")
