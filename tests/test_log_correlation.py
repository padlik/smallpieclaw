"""Correlation identity tests (improve-log-quality D4): call ids, step binding,
and run-context reset for child runs."""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import threading
from unittest.mock import MagicMock

import pytest
import structlog

import agent_logging
import sqlite_log
from tests.execution_harness import RecordingExecutor, ScriptedLLM, make_outcome, run_react


@pytest.fixture(autouse=True)
def _clean_context():
    structlog.contextvars.clear_contextvars()
    yield
    structlog.contextvars.clear_contextvars()


def _ctx() -> dict:
    return structlog.contextvars.get_contextvars()


class TestNewCallId:
    def test_format_is_twelve_lowercase_hex_chars(self):
        assert re.fullmatch(r"[0-9a-f]{12}", agent_logging.new_call_id())

    def test_ids_are_unique(self):
        ids = {agent_logging.new_call_id() for _ in range(5000)}
        assert len(ids) == 5000


class TestBindRunContext:
    def test_binds_parent_call_id(self):
        agent_logging.bind_run_context(trace="r-1", agent="sa-1", parent_call_id="c1")
        assert _ctx()["parent_call_id"] == "c1"

    def test_resets_inherited_call_id_and_step(self):
        structlog.contextvars.bind_contextvars(trace="r-0", call_id="c1", step=4)

        agent_logging.bind_run_context(trace="r-1", agent="sa-1", parent_call_id="c1")

        ctx = _ctx()
        assert "call_id" not in ctx
        assert "step" not in ctx
        assert ctx["trace"] == "r-1"

    def test_reset_restores_enclosing_call_id_and_step(self):
        structlog.contextvars.bind_contextvars(trace="r-0", call_id="c1", step=4)
        tokens = agent_logging.bind_run_context(trace="r-1", parent_call_id="c1")

        agent_logging.reset_run_context(tokens)

        ctx = _ctx()
        assert ctx["call_id"] == "c1" and ctx["step"] == 4
        assert ctx["trace"] == "r-0"
        assert "parent_call_id" not in ctx

    def test_without_parent_call_id_keeps_bound_parent(self):
        """A nested bind (e.g. react_loop after the supervisor) keeps parent_call_id."""
        agent_logging.bind_run_context(trace="r-1", parent_call_id="c1")
        agent_logging.bind_run_context(trace="r-1", agent="sa-1")
        assert _ctx()["parent_call_id"] == "c1"


class TestStepBinding:
    def test_step_bound_after_each_increment_and_cleared_at_run_end(self):
        seen_steps: list = []

        def _record(_args):
            seen_steps.append(_ctx().get("step"))
            return make_outcome(output="ok")

        llm = ScriptedLLM([
            json.dumps({"action": "tool", "tool": "shell", "args": {"command": "a"}}),
            json.dumps({"action": "tool", "tool": "shell", "args": {"command": "b"}}),
            json.dumps({"action": "finish", "result": "done"}),
        ])
        executor = RecordingExecutor({"shell": _record})

        run_react(llm, executor, "goal")

        assert seen_steps == [1, 2]
        assert "step" not in _ctx()


# ---------------------------------------------------------------------------
# 6.2 — tool spans bind call_id for the call's duration
# ---------------------------------------------------------------------------

@pytest.fixture
def log_store(tmp_path):
    """Configure real logging into a temp store; restore global logging after."""
    root = logging.getLogger()
    saved_handlers, saved_level = root.handlers[:], root.level
    db_path = agent_logging.setup_logging(str(tmp_path / "agent.log"), backup_count=1)
    yield db_path
    agent_logging.shutdown_log_store()
    for handler in root.handlers[:]:
        root.removeHandler(handler)
    for handler in saved_handlers:
        root.addHandler(handler)
    root.setLevel(saved_level)
    structlog.reset_defaults()


def _rows(db_path: str) -> list[dict]:
    writer = sqlite_log._active_writer
    if writer is not None:
        writer.flush()
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute("SELECT * FROM events ORDER BY id").fetchall()
    finally:
        conn.close()
    return [sqlite_log.row_to_record(row) for row in rows]


def _nested_warning(tag: str) -> None:
    logging.getLogger("tests.nested").warning("inside call %s", tag)


def _ok(output: str = "ok") -> dict:
    return {"success": True, "output": output, "error": "", "exit_code": 0}


def _span(records: list[dict], call_id: str) -> list[str]:
    return [r.get("event_type") or r["msg"] for r in records if r.get("call_id") == call_id]


class TestBuiltinToolSpan:
    def test_start_nested_and_end_share_call_id_and_step(
        self, log_store, make_builtin_executor
    ):
        exc = make_builtin_executor()

        def _handler(_args, _ctx):
            _nested_warning("a")
            return _ok()

        exc._exec_table["log_query"] = _handler
        agent_logging.bind_step(4)

        exc.execute("log_query", {})

        records = _rows(log_store)
        start = next(r for r in records if r.get("event_type") == "TOOL_START")
        assert re.fullmatch(r"[0-9a-f]{12}", start["call_id"])
        assert start["step"] == 4
        assert _span(records, start["call_id"]) == [
            "TOOL_START", "inside call a", "TOOL_END",
        ]
        assert all(r["step"] == 4 for r in records if r.get("call_id") == start["call_id"])
        assert "call_id" not in _ctx()

    def test_raised_failure_closes_with_same_call_id(self, log_store, make_builtin_executor):
        exc = make_builtin_executor()

        def _boom(_args, _ctx):
            raise RuntimeError("boom")

        exc._exec_table["log_query"] = _boom

        with pytest.raises(RuntimeError):
            exc.execute("log_query", {})

        records = _rows(log_store)
        start = next(r for r in records if r.get("event_type") == "TOOL_START")
        assert _span(records, start["call_id"]) == ["TOOL_START", "TOOL_FAILED"]
        assert "call_id" not in _ctx()

    def test_parallel_calls_pair_unambiguously(self, log_store, make_builtin_executor):
        exc = make_builtin_executor()
        barrier = threading.Barrier(2)

        def _handler(args, _ctx):
            barrier.wait(timeout=5)
            _nested_warning(args["tag"])
            barrier.wait(timeout=5)
            return _ok()

        exc._exec_table["log_query"] = _handler
        threads = [
            threading.Thread(target=exc.execute, args=("log_query", {"tag": tag}))
            for tag in ("x", "y")
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)

        records = _rows(log_store)
        call_ids = {r["call_id"] for r in records if r.get("event_type") == "TOOL_START"}
        assert len(call_ids) == 2
        spans = sorted(_span(records, cid) for cid in call_ids)
        assert spans == [
            ["TOOL_START", "inside call x", "TOOL_END"],
            ["TOOL_START", "inside call y", "TOOL_END"],
        ]


class TestReactToolSpan:
    def test_mcp_call_span_carries_call_id_and_step(self, log_store):
        mcp = MagicMock()
        mcp.has_tool.side_effect = lambda name: name == "remote_tool"

        def _call_tool(_name, _args, **_kwargs):
            _nested_warning("mcp")
            return _ok()

        mcp.call_tool.side_effect = _call_tool
        llm = ScriptedLLM([
            json.dumps({"action": "tool", "tool": "remote_tool", "args": {}}),
            json.dumps({"action": "finish", "result": "done"}),
        ])

        builtins = MagicMock(path_policy=None)
        builtins.is_builtin.return_value = False

        run_react(llm, RecordingExecutor(), "goal", mcp_manager=mcp, builtin_executor=builtins)

        records = _rows(log_store)
        start = next(r for r in records if r.get("event_type") == "TOOL_START")
        assert _span(records, start["call_id"]) == [
            "TOOL_START", "inside call mcp", "TOOL_END",
        ]
        assert all(r["step"] == 1 for r in records if r.get("call_id") == start["call_id"])


# ---------------------------------------------------------------------------
# 6.3 — deferred calls close with their TOOL_START identity
# ---------------------------------------------------------------------------

class TestDeferredCallContext:
    _IDENTITY = ("call_id", "step", "trace", "agent", "prompt_id")

    def _stage(self, exc) -> tuple[str, dict]:
        """Defer a file_write at step 2 inside a run; return token and START record."""
        exc._exec_table["file_write"] = lambda args, _ctx: exc._requires_confirmation(
            "file_write", args, "write a file",
        )
        tokens = agent_logging.bind_run_context(trace="r-deadbeef", agent="main", prompt_id="7")
        agent_logging.bind_step(2)
        result = exc.execute("file_write", {"path": "x", "content": "y"})
        agent_logging.reset_run_context(tokens)
        assert result["requires_confirmation"] is True
        return result["token"]

    def _on_other_thread(self, fn) -> None:
        thread = threading.Thread(target=fn)
        thread.start()
        thread.join(timeout=10)

    def _identity(self, record: dict) -> tuple:
        return tuple(record.get(key) for key in self._IDENTITY)

    def test_confirm_on_another_thread_closes_with_original_context(
        self, log_store, make_builtin_executor
    ):
        exc = make_builtin_executor()
        token = self._stage(exc)

        def _run(_tool, _args, chunk_callback=None):
            _nested_warning("confirmed")
            return _ok()

        exc._run = _run
        self._on_other_thread(lambda: exc.confirm(token))

        records = _rows(log_store)
        start = next(r for r in records if r.get("event_type") == "TOOL_START")
        end = next(r for r in records if r.get("event_type") == "TOOL_END")
        nested = next(r for r in records if r["msg"] == "inside call confirmed")
        assert self._identity(start) == (start["call_id"], 2, "r-deadbeef", "main", "7")
        assert self._identity(end) == self._identity(start)
        assert nested["call_id"] == start["call_id"]

    def test_cancel_on_another_thread_closes_cancelled_with_original_context(
        self, log_store, make_builtin_executor
    ):
        exc = make_builtin_executor()
        token = self._stage(exc)

        self._on_other_thread(lambda: exc.cancel(token))

        records = _rows(log_store)
        start = next(r for r in records if r.get("event_type") == "TOOL_START")
        end = next(r for r in records if r.get("event_type") == "TOOL_END")
        assert end["cancelled"] is True
        assert self._identity(end) == self._identity(start)
        assert "call_id" not in _ctx()


# ---------------------------------------------------------------------------
# 7.7 — MCP tool failures carry server, args, error_type and err
# ---------------------------------------------------------------------------

class TestMcpFailureFields:
    def test_timed_out_mcp_call_records_failure_fields(self, monkeypatch):
        from mcp_client import _may_have_run_outcome

        events: list[tuple[str, dict]] = []
        real_log_event = agent_logging.log_event

        def _recording(event, message, **fields):
            events.append((str(event), fields))
            real_log_event(event, message, **fields)

        monkeypatch.setattr(agent_logging, "log_event", _recording)

        mcp = MagicMock()
        mcp.has_tool.side_effect = lambda name: name == "fetch"
        mcp.server_name_for_tool.side_effect = lambda name: "web" if name == "fetch" else ""
        mcp.call_tool.return_value = _may_have_run_outcome("web", "tool 'fetch' timeout", False)
        builtins = MagicMock(path_policy=None)
        builtins.is_builtin.return_value = False
        llm = ScriptedLLM([
            json.dumps({"action": "tool", "tool": "fetch",
                        "args": {"url": "https://docs.example.test/page"}}),
            json.dumps({"action": "finish", "result": "done"}),
        ])

        run_react(llm, RecordingExecutor(), "goal", mcp_manager=mcp, builtin_executor=builtins)

        (start,) = [f for n, f in events if n == "TOOL_START"]
        (failed,) = [f for n, f in events if n == "TOOL_FAILED"]
        for fields in (start, failed):
            assert fields["tool"] == "fetch"
            assert fields["server"] == "web"
            assert "https://docs.example.test/page" in fields["args"]
        assert isinstance(failed["dur_ms"], int)
        assert failed["error_type"] == "mcp_may_have_run"
        assert "tool 'fetch' timeout" in failed["err"]
        assert "exit" not in failed
        assert failed["exit_code"] == mcp.call_tool.return_value["exit_code"]
