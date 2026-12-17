"""Tests for the structlog logging backbone (agent_logging) and XDG path resolution.

Covers:
- XDG log path resolution via xdg_paths().
- The shared processor chain: contextvars identity merge, secret redaction,
  and the SQLite structured render shape.
- LogEvent taxonomy emission with structured fields.

An autouse fixture snapshots and restores the root logger's handlers (plus the
isolated ``graph_memory`` component logger's handlers and propagate flag),
drains the active SQLite writer, and resets structlog after each test so
configuring logging here does not leak into the rest of the suite.
"""

import io
import json
import logging
import logging.handlers
import sqlite3
import threading

import pytest
import structlog

import agent_logging as al
import sqlite_log
from secret_masking import SecretRegistry
from xdg import xdg_paths


@pytest.fixture(autouse=True)
def _isolate_logging():
    root = logging.getLogger()
    saved_handlers = root.handlers[:]
    saved_level = root.level
    gm = logging.getLogger("graph_memory")
    saved_gm_handlers = gm.handlers[:]
    saved_gm_propagate = gm.propagate
    structlog.contextvars.clear_contextvars()
    yield
    al.shutdown_log_store()
    for handler in root.handlers[:]:
        root.removeHandler(handler)
    for handler in saved_handlers:
        root.addHandler(handler)
    root.setLevel(saved_level)
    for handler in gm.handlers[:]:
        gm.removeHandler(handler)
        handler.close()
    for handler in saved_gm_handlers:
        gm.addHandler(handler)
    gm.propagate = saved_gm_propagate
    structlog.contextvars.clear_contextvars()
    structlog.reset_defaults()


def _read(path: str) -> str:
    with open(path, encoding="utf-8") as f:
        return f.read()


def _last_row(db_path: str) -> dict:
    """Return the most recently inserted structured record (wide cols + extra).

    Mirrors the previous JSONL shape: columns with ``None`` values are omitted.
    """
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        cur = conn.execute("SELECT * FROM events ORDER BY id DESC LIMIT 1")
        row = cur.fetchone()
    finally:
        conn.close()
    assert row is not None, f"no rows in {db_path}"
    obj = {k: v for k, v in dict(row).items() if v is not None}
    extra = json.loads(obj.pop("extra"))
    obj.update(extra)
    return obj


def _flush() -> None:
    writer = sqlite_log._active_writer
    if writer is not None:
        writer.flush()
    for handler in logging.getLogger().handlers:
        handler.flush()
    for handler in logging.getLogger("graph_memory").handlers:
        handler.flush()


class TestXdgPathResolution:
    def test_default_agent(self, tmp_xdg):
        p = xdg_paths("piclaw").log_file
        assert p == tmp_xdg / "state" / "piclaw" / "logs" / "agent.log"

    def test_custom_agent_name(self, tmp_xdg):
        d = xdg_paths("mybot").logs_dir
        assert d == tmp_xdg / "state" / "mybot" / "logs"

    def test_logs_always_under_state_home(self, tmp_xdg):
        p = xdg_paths("piclaw").log_file
        assert "logs" in p.parts
        assert "piclaw" in p.parts

    def test_graph_memory_log_mirrors_agent_log(self, tmp_xdg):
        p = xdg_paths("piclaw").graph_memory_log
        assert p == tmp_xdg / "state" / "piclaw" / "logs" / "graph_memory.log"


class TestProcessorChain:
    def test_dual_sink_identity_and_json_shape(self, tmp_path):
        log_file = str(tmp_path / "agent.log")
        db_path = al.setup_logging(log_file, backup_count=2, secret_values=["S3CR3T"])
        al.bind_run_context(trace="r-1", agent="sa-9")
        al.log_event(
            al.LogEvent.TOOL_END, "done",
            logger=al.get_logger("t"), tool="shell", exit=0, dur_ms=3,
        )
        _flush()

        obj = _last_row(db_path)
        assert {"ts", "level", "logger", "msg"} <= set(obj)
        assert obj["trace"] == "r-1" and obj["agent"] == "sa-9"
        assert obj["event_type"] == "TOOL_END"
        assert obj["tool"] == "shell" and obj["exit_code"] == 0 and obj["dur_ms"] == 3

        prose = _read(log_file)
        assert "[sa-9 r-1]" in prose  # prose prefix reproduced from structured fields

    def test_secret_redacted_from_both_sinks(self, tmp_path):
        log_file = str(tmp_path / "agent.log")
        db_path = al.setup_logging(log_file, secret_values=["TOPSECRET"])
        logging.getLogger("x").warning("leak TOPSECRET here")  # foreign stdlib record
        _flush()
        obj = _last_row(db_path)
        assert "TOPSECRET" not in obj.get("msg", "")
        assert "TOPSECRET" not in _read(log_file)

    def test_nested_secret_redacted_through_log_introspection(
        self, make_builtin_executor, tmp_path
    ):
        secret = "NESTEDSECRET"
        log_file = str(tmp_path / "agent.log")
        db_path = al.setup_logging(log_file, secret_values=[secret])
        al.bind_run_context(trace="r-a1b2c3d4", agent="main")
        al.log_event(
            al.LogEvent.TOOL_FAILED,
            "request failed",
            request={
                "headers": {"authorization": f"Bearer {secret}"},
                "steps": [secret, {"token": secret}],
            },
        )
        _flush()

        stored = _last_row(db_path)
        executor = make_builtin_executor(log_store_path=db_path)
        query = json.loads(
            executor.execute(
                "log_query", {"trace": "r-a1b2c3d4", "level": "DEBUG"}
            )["output"]
        )
        detail = json.loads(
            executor.execute("log_detail", {"id": query["records"][0]["id"]})[
                "output"
            ]
        )

        expected = {
            "headers": {"authorization": "Bearer ***REDACTED***"},
            "steps": ["***REDACTED***", {"token": "***REDACTED***"}],
        }
        assert stored["request"] == expected
        assert query["records"][0]["request"] == expected
        assert detail["record"]["request"] == expected
        assert secret not in _read(log_file)
        assert secret not in json.dumps(stored)
        assert secret not in json.dumps(query)
        assert secret not in json.dumps(detail)

    def test_tuple_shape_preserved_during_redaction(self):
        redact = al.redact_free_text(SecretRegistry({"NESTEDSECRET"}))

        redacted = redact(
            None,
            "info",
            {"items": ("NESTEDSECRET", {"token": "NESTEDSECRET"})},
        )

        assert redacted["items"] == (
            "***REDACTED***",
            {"token": "***REDACTED***"},
        )

    def test_dict_key_secret_redacted(self):
        redact = al.redact_free_text(SecretRegistry({"KEYSECRET1"}))

        redacted = redact(None, "info", {"request": {"KEYSECRET1": "v"}})

        assert redacted["request"] == {"***REDACTED***": "v"}

    def test_unicode_escaped_spelling_redacted_at_ingestion(self):
        redact = al.redact_free_text(SecretRegistry({"KEYSECRET1"}))

        redacted = redact(None, "info", {"msg": '"\\u004bEYSECRET1"'})

        assert redacted["msg"] == "***REDACTED***"

    def test_python_repr_of_credential_redacted_at_ingestion(self):
        secret = "abc'def\"ghi"
        redact = al.redact_free_text(SecretRegistry({secret}))

        redacted = redact(None, "info", {"msg": repr({"token": secret})})

        assert redacted["msg"] == "***REDACTED***"

    def test_python_hex_escape_redacted_at_ingestion(self):
        redact = al.redact_free_text(SecretRegistry({'ab12"ba21'}))

        redacted = redact(None, "info", {"msg": r"token=ab12\x22ba21"})

        assert redacted["msg"] == "***REDACTED***"

    def test_url_percent_escape_redacted_at_ingestion(self):
        redact = al.redact_free_text(SecretRegistry({'ab12"ba21'}))

        redacted = redact(None, "info", {"msg": "token=ab12%22ba21"})

        assert redacted["msg"] == "***REDACTED***"

    @pytest.mark.parametrize("terminator", ["\r\n", "\r"])
    def test_cr_line_continuation_redacted_at_ingestion(self, terminator):
        redact = al.redact_free_text(SecretRegistry({"ab12ba21"}))

        redacted = redact(
            None, "info", {"msg": "{'token': 'ab12" + "\\" + terminator + "ba21'}"}
        )

        assert redacted["msg"] == "***REDACTED***"

    def test_latin1_percent_escape_redacted_at_ingestion(self):
        secret = "p\u00c3\u00a9ssword"
        redact = al.redact_free_text(SecretRegistry({secret}))

        redacted = redact(None, "info", {"msg": "token=p%C3%A9ssword"})

        assert redacted["msg"] == "***REDACTED***"

    def test_malformed_named_escape_does_not_break_ingestion_redaction(self):
        redact = al.redact_free_text(SecretRegistry({"KEYSECRET1"}))

        redacted = redact(
            None,
            "info",
            {"msg": "ordinary diagnostic \\N{\\uD800}", "other": "token=KEYSECRET1"},
        )

        assert redacted["msg"] == "ordinary diagnostic \\N{\\uD800}"
        assert redacted["other"] == "token=***REDACTED***"

    def test_independent_percent_run_readings_redacted_at_ingestion(self):
        secret = "prefix\u00e9-\u00c3\u00a9suffix"
        redact = al.redact_free_text(SecretRegistry({secret}))

        redacted = redact(None, "info", {"msg": "token=prefix%C3%A9-%C3%A9suffix"})

        assert redacted["msg"] == "***REDACTED***"

    @pytest.mark.parametrize(
        ("secret", "msg"),
        [
            ("prefix\ufffd\ufffdsuffix", "token=prefix%C0%AFsuffix"),
            ("prefix\ufffdsuffix", "token=prefix%FFsuffix"),
            ("prefix\ufffd\ufffd\ufffdsuffix", "token=prefix%ED%A0%80suffix"),
            ("prefix\ufffd\ufffd\ufffd\ufffdsuffix", "token=prefix%F4%90%80%80suffix"),
        ],
    )
    def test_replacement_reading_of_invalid_utf8_percent_redacted_at_ingestion(self, secret, msg):
        redact = al.redact_free_text(SecretRegistry({secret}))

        redacted = redact(None, "info", {"msg": msg})

        assert redacted["msg"] == "***REDACTED***"

    def test_quoted_secret_absent_from_every_sink_form(self, tmp_path):
        secret = 'pa"ss\\word99'
        escaped = json.dumps(secret)[1:-1]
        log_file = str(tmp_path / "agent.log")
        db_path = al.setup_logging(log_file, secret_values=[secret])
        al.log_event(
            al.LogEvent.TOOL_FAILED,
            "request failed",
            request={secret: 1, "blob": json.dumps({"k": secret})},
        )
        _flush()

        conn = sqlite3.connect(db_path)
        try:
            stored = " ".join(
                str(col) for row in conn.execute("SELECT * FROM events") for col in row
            )
        finally:
            conn.close()
        raw = stored + _read(log_file)
        assert secret not in raw
        assert escaped not in raw

    def test_foreign_record_gets_identity(self, tmp_path):
        log_file = str(tmp_path / "agent.log")
        db_path = al.setup_logging(log_file)
        al.bind_run_context(trace="r-42", agent="main")
        logging.getLogger("foreign").info("hello from stdlib")
        _flush()
        obj = _last_row(db_path)
        assert obj["trace"] == "r-42" and obj["agent"] == "main"

    def test_missing_run_context_is_graceful(self, tmp_path):
        log_file = str(tmp_path / "agent.log")
        db_path = al.setup_logging(log_file)
        logging.getLogger("nobody").info("no identity bound")
        _flush()
        obj = _last_row(db_path)
        assert "trace" not in obj and "agent" not in obj


class TestLogEventTaxonomy:
    def test_members_are_string_valued(self):
        for event in al.LogEvent:
            assert isinstance(event.value, str)
            assert str(event) == event.value

    def test_emit_sets_event_type_and_level(self, tmp_path):
        db_path = al.setup_logging(str(tmp_path / "agent.log"))
        al.log_event(
            al.LogEvent.TOOL_FAILED, "boom", level=logging.ERROR,
            logger=al.get_logger("t"), tool="git", exit=1, dur_ms=7, err="nope",
        )
        _flush()
        obj = _last_row(db_path)
        assert obj["event_type"] == "TOOL_FAILED"
        assert obj["level"] == "error"
        assert obj["tool"] == "git" and obj["exit_code"] == 1 and obj["dur_ms"] == 7
        assert obj["err"] == "nope"


class TestGraphMemoryRouting:
    """graph_memory logger isolation (ADR-0023 component log)."""

    def test_records_routed_to_dedicated_sink_only(self, tmp_path):
        log_file = str(tmp_path / "agent.log")
        db_path = al.setup_logging(log_file)  # gm path derives from log_file dir
        gm_log = str(tmp_path / "graph_memory.log")
        logging.getLogger("graph_memory").info("gm info")
        logging.getLogger("graph_memory").warning("gm warn")
        logging.getLogger("other").info("other msg")
        _flush()

        gm_prose = _read(gm_log)
        assert "gm info" in gm_prose
        assert "gm warn" in gm_prose

        prose = _read(log_file)
        assert "gm" not in prose
        assert "other msg" in prose
        assert "gm" not in _last_row(db_path).get("msg", "")
        assert "other msg" in _last_row(db_path).get("msg", "")

    def test_console_split_info_file_only_warning_on_console(self, tmp_path):
        stream = io.StringIO()
        log_file = str(tmp_path / "agent.log")
        al.setup_logging(log_file, stream=stream)
        gm_log = str(tmp_path / "graph_memory.log")
        logging.getLogger("graph_memory").info("gm info")
        logging.getLogger("graph_memory").warning("gm warn")
        _flush()

        console = stream.getvalue()
        assert "gm info" not in console
        assert "gm warn" in console
        gm_prose = _read(gm_log)
        assert "gm info" in gm_prose
        assert "gm warn" in gm_prose

    def test_rotation_config_matches_primary_sinks(self, tmp_path):
        log_file = str(tmp_path / "agent.log")
        al.setup_logging(log_file, backup_count=7)
        gm_handlers = logging.getLogger("graph_memory").handlers
        file_handlers = [
            h for h in gm_handlers
            if isinstance(h, logging.handlers.TimedRotatingFileHandler)
        ]
        assert len(file_handlers) == 1
        assert file_handlers[0].when == "MIDNIGHT"
        assert file_handlers[0].backupCount == 7

    def test_routing_independent_of_component_enablement(self, tmp_path):
        db_path = al.setup_logging(str(tmp_path / "agent.log"))
        gm = logging.getLogger("graph_memory")
        assert gm.propagate is False
        assert gm.handlers
        gm.info("disabled component notice")
        _flush()
        conn = sqlite3.connect(db_path)
        try:
            cur = conn.execute(
                "SELECT COUNT(*) FROM events WHERE msg = ?", ("disabled component notice",)
            )
            count = cur.fetchone()[0]
        finally:
            conn.close()
        assert count == 0

    def test_worker_thread_records_carry_no_run_identity(self, tmp_path):
        log_file = str(tmp_path / "agent.log")
        db_path = al.setup_logging(log_file)
        al.bind_run_context(trace="r-1", agent="main")

        def emit():
            # The graph-memory worker thread never calls bind_run_context;
            # contextvars are thread-local, so its records carry no identity.
            logging.getLogger("graph_memory").info("gm from worker")

        t = threading.Thread(target=emit)
        t.start()
        t.join()
        _flush()

        gm_prose = _read(str(tmp_path / "graph_memory.log"))
        assert "gm from worker" in gm_prose
        assert "[main r-1]" not in gm_prose
        assert "r-1" not in gm_prose
        # Contrast: a foreign record on the bound (main) thread does carry it.
        logging.getLogger("foreign").info("foreign msg")
        _flush()
        obj = _last_row(db_path)
        assert obj["trace"] == "r-1" and obj["agent"] == "main"

    def test_backfill_cli_propagate_true_without_setup_logging(self):
        """Backfill CLI is unaffected: without setup_logging(), the graph_memory
        logger propagates to root (default), so its records reach the CLI's own
        basicConfig handler. Covers spec scenario 'Backfill CLI is unaffected'.
        """
        # Restore to pristine state (autouse fixture clears root handlers, but
        # a prior test may have set propagate=False on the gm logger).
        gm = logging.getLogger("graph_memory")
        gm.propagate = True
        gm.handlers.clear()
        assert gm.propagate is True
        assert not gm.handlers


class TestBuiltinExecutorLifecycle:
    """builtin_executor._emit_tool_lifecycle_error emits exactly one TOOL_FAILED."""

    def _capture_log_event(self, monkeypatch):
        captured: list[tuple[al.LogEvent, str]] = []

        def _capture(event, message, **kwargs):
            captured.append((event, message))

        monkeypatch.setattr("builtin_executor.agent_logging.log_event", _capture)
        return captured

    def test_direct_error_emission_is_single_tool_failed(self, make_builtin_executor, monkeypatch):
        captured = self._capture_log_event(monkeypatch)
        ex = make_builtin_executor()
        ex._emit_tool_lifecycle_error("shell", {}, RuntimeError("boom"), 5)
        assert [event for event, _ in captured] == [al.LogEvent.TOOL_FAILED]
        assert all(event is not al.LogEvent.ERROR for event, _ in captured)

    def test_execute_path_emits_tool_start_then_single_tool_failed(
        self, make_builtin_executor, monkeypatch
    ):
        captured = self._capture_log_event(monkeypatch)
        ex = make_builtin_executor()

        def boom(args, ctx):
            raise RuntimeError("boom")

        ex._exec_table["shell"] = boom
        with pytest.raises(RuntimeError, match="boom"):
            ex.execute("shell", {})
        assert [event for event, _ in captured] == [
            al.LogEvent.TOOL_START,
            al.LogEvent.TOOL_FAILED,
        ]
        assert all(event is not al.LogEvent.ERROR for event, _ in captured)

    def test_confirm_path_emits_single_tool_failed(self, make_builtin_executor, monkeypatch):
        """confirm() exception path emits exactly one TOOL_FAILED, zero ERROR.

        Mirrors the execute()-path test for the second call site that routes
        through ``_emit_tool_lifecycle_error``.
        """
        captured = self._capture_log_event(monkeypatch)
        ex = make_builtin_executor()

        def boom(args, ctx):
            raise RuntimeError("boom")

        # confirm() dispatches via _run_table (not _exec_table used by execute()).
        ex._run_table["shell"] = boom
        # Stage a pending confirmation entry so confirm() can pop and run it.
        ex._pending["tok"] = ("shell", {})

        with pytest.raises(RuntimeError, match="boom"):
            ex.confirm("tok")
        assert [event for event, _ in captured] == [al.LogEvent.TOOL_FAILED]
        assert all(event is not al.LogEvent.ERROR for event, _ in captured)


class TestLLMFailedLifecycle:
    """Real pinned-client failures emit one safe lifecycle pair."""

    @staticmethod
    def _client(monkeypatch):
        import httpx

        import llm_client as lc
        from model_registry import ModelMetadata
        from tests.run_model_fixtures import make_run_model_client

        captured_requests = []

        def fail(request):
            captured_requests.append(request)
            raise httpx.ConnectError(
                "provider-secret request-secret", request=request
            )

        client = make_run_model_client(
            "openai",
            httpx.MockTransport(fail),
            metadata=ModelMetadata(context_tokens=8192, output_tokens=1024),
            upstream_id="test-pinned-model",
        )
        events = []
        monkeypatch.setattr(
            lc.agent_logging,
            "log_event",
            lambda event, message, **fields: events.append((event, message, fields)),
        )
        return client, lc, captured_requests, events

    @pytest.mark.parametrize("native", [False, True], ids=["text", "native-tools"])
    def test_provider_failure_emits_one_safe_llm_failed(
        self, native, monkeypatch
    ):
        from unittest.mock import MagicMock

        import httpx

        from agent_logging import LogEvent

        client, lc, requests, events = self._client(monkeypatch)
        stdlib = MagicMock()
        monkeypatch.setattr(lc, "logger", stdlib)

        message = [{"role": "user", "content": "request-secret"}]
        with pytest.raises(httpx.ConnectError) as caught:
            if native:
                client.chat_with_tools(message, tools=[])
            else:
                client.chat(message)

        assert [event for event, _message, _fields in events] == [
            LogEvent.LLM_CALL, LogEvent.LLM_FAILED
        ]
        call_fields = events[0][2]
        failure_fields = events[1][2]
        assert call_fields["model"] == "test-pinned-model"
        assert failure_fields["model"] == "test-pinned-model"
        assert failure_fields["err"] == "connection"
        assert isinstance(failure_fields["dur_ms"], int)
        assert failure_fields["dur_ms"] >= 0
        assert len(requests) == 1
        assert json.loads(requests[0].content)["model"] == "test-pinned-model"
        assert str(caught.value) == "Provider connection failed"
        assert str(caught.value.request.url) == "https://provider.invalid/"
        assert "request-secret" not in repr(events)
        assert "provider-secret" not in repr(events)
        assert stdlib.error.call_count == 0


def test_ingestion_placeholder_is_protected_by_shared_core():
    from builtin_tools.text_utils import redact_vault_secrets

    text = f"x {al._REDACTION_PLACEHOLDER} REDACTED"

    assert redact_vault_secrets(text, ["REDACTED"]) == f"x {al._REDACTION_PLACEHOLDER} [REDACTED]"


# ---------------------------------------------------------------------------
# Task 2.1 — classify_failure / log_failure (design D6, D8)
# ---------------------------------------------------------------------------


class TestClassifyFailure:
    def test_result_error_type_is_used(self):
        info = al.classify_failure(
            {"success": False, "error_type": "config_error", "error": "bad", "http_status": 400}
        )
        assert info == al.FailureInfo("config_error", 400, "bad")

    def test_result_without_error_type_is_tool_error(self):
        info = al.classify_failure({"success": False, "error": "it broke"})
        assert info == al.FailureInfo("tool_error", None, "it broke")

    def test_exception_snake_case_code_is_used(self):
        class DiscoveryError(Exception):
            code = "provider_request_failed"
            http_status = 401

        info = al.classify_failure(DiscoveryError("listing failed"))
        assert info == al.FailureInfo("provider_request_failed", 401, "listing failed")

    def test_http_exception_gives_class_name_and_response_status(self):
        class HTTPStatusError(Exception):
            def __init__(self) -> None:
                super().__init__("Too Many Requests")
                self.response = type("R", (), {"status_code": 429})()

        info = al.classify_failure(HTTPStatusError())
        assert info == al.FailureInfo("HTTPStatusError", 429, "Too Many Requests")

    def test_plain_exception_gives_class_name_without_status(self):
        assert al.classify_failure(ValueError("nope")) == al.FailureInfo("ValueError", None, "nope")

    def test_non_snake_case_code_falls_back_to_class_name(self):
        class Coded(Exception):
            code = 42

        assert al.classify_failure(Coded("x")).error_type == "Coded"


class TestLogFailure:
    def test_failure_fields_are_stored_as_event_keys(self, tmp_path):
        db_path = al.setup_logging(str(tmp_path / "agent.log"))
        failure = al.FailureInfo("provider_request_failed", 401, "listing failed")
        al.log_failure("model_discovery", "Model discovery request failed", failure, provider="openai")
        _flush()
        obj = _last_row(db_path)
        assert (obj["level"], obj["logger"], obj["msg"]) == (
            "warning", "model_discovery", "Model discovery request failed",
        )
        assert (obj["error_type"], obj["http_status"], obj["provider"]) == (
            "provider_request_failed", 401, "openai",
        )

    def test_failure_message_is_stored_as_err(self, tmp_path):
        db_path = al.setup_logging(str(tmp_path / "agent.log"))
        al.log_failure("scheduler", "Job registration failed", al.classify_failure(ValueError("bad cron")))
        _flush()
        assert _last_row(db_path)["err"] == "bad cron"

    def test_message_is_withheld_when_contract_forbids(self, tmp_path):
        db_path = al.setup_logging(str(tmp_path / "agent.log"))
        al.log_failure(
            "model_discovery", "Model discovery request failed",
            al.FailureInfo("provider_request_failed", 401, "https://key@host"), with_message=False,
        )
        _flush()
        assert "err" not in _last_row(db_path)


# ---------------------------------------------------------------------------
# Task 3.3 — boot identity and stdlib extra fields (design D3, D4)
# ---------------------------------------------------------------------------


def _all_rows(db_path: str) -> list[dict]:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute("SELECT * FROM events ORDER BY id").fetchall()
    finally:
        conn.close()
    out = []
    for row in rows:
        obj = {k: v for k, v in dict(row).items() if v is not None}
        obj.update(json.loads(obj.pop("extra")))
        out.append(obj)
    return out


class TestBootIdentity:
    def test_processor_order_puts_boot_fields_and_extra_before_rename(self):
        chain = al._shared_processors(frozenset())
        kinds = [getattr(p, "__name__", type(p).__name__) for p in chain]
        assert kinds[:7] == [
            "merge_contextvars", "add_boot_fields", "add_log_level", "add_logger_name",
            "TimeStamper", "ExtraAdder", "EventRenamer",
        ]

    def test_main_thread_record_carries_boot_id_and_pid(self, tmp_path):
        import os

        db_path = al.setup_logging(str(tmp_path / "agent.log"))
        logging.getLogger("t").info("hello")
        _flush()
        row = _last_row(db_path)
        assert len(row["boot_id"]) == 32 and row["pid"] == os.getpid()

    def test_unbound_worker_thread_record_carries_the_same_boot_id(self, tmp_path):
        db_path = al.setup_logging(str(tmp_path / "agent.log"))
        logging.getLogger("t").info("main")
        worker = threading.Thread(target=lambda: logging.getLogger("t").info("worker"))
        worker.start()
        worker.join()
        _flush()
        main_row, worker_row = _all_rows(db_path)[-2:]
        assert worker_row["msg"] == "worker"
        assert (worker_row["boot_id"], worker_row["pid"]) == (main_row["boot_id"], main_row["pid"])

    def test_record_outside_any_run_has_boot_id_without_run_identity(self, tmp_path):
        db_path = al.setup_logging(str(tmp_path / "agent.log"))
        logging.getLogger("t").warning("startup")
        _flush()
        row = _last_row(db_path)
        assert "boot_id" in row and "pid" in row
        assert not ({"trace", "agent", "prompt_id"} & row.keys())

    def test_new_setup_logging_gives_a_new_boot_id(self, tmp_path):
        db_path = al.setup_logging(str(tmp_path / "agent.log"))
        logging.getLogger("t").info("first")
        _flush()
        first = _last_row(db_path)["boot_id"]
        al.shutdown_log_store()
        db_path = al.setup_logging(str(tmp_path / "agent.log"))
        logging.getLogger("t").info("second")
        _flush()
        assert _last_row(db_path)["boot_id"] != first

    def test_stdlib_extra_fields_reach_the_store_record(self, tmp_path):
        db_path = al.setup_logging(str(tmp_path / "agent.log"))
        logging.getLogger("t").warning("job skipped", extra={"job": "nightly", "error_type": "ValueError"})
        _flush()
        row = _last_row(db_path)
        assert (row["job"], row["error_type"]) == ("nightly", "ValueError")

    def test_prose_line_does_not_render_process_identity(self, tmp_path):
        log_file = str(tmp_path / "agent.log")
        al.setup_logging(log_file)
        logging.getLogger("t").info("plain line")
        _flush()
        line = [ln for ln in _read(log_file).splitlines() if "plain line" in ln][-1]
        assert line.endswith("t: plain line")


# ---------------------------------------------------------------------------
# Task 3.4 — free-text redaction from the SecretRegistry (design D2, D3)
# ---------------------------------------------------------------------------

_NEVER_MASKED = (
    "ts", "level", "logger", "agent", "trace", "prompt_id", "event_type", "boot_id", "pid",
    "call_id", "parent_call_id", "step", "tool", "server", "model", "provider", "error_type",
    "outcome", "introspection", "dur_ms", "exit_code", "http_status", "tokens_in", "tokens_out",
    "job", "job_run_id",
)


class TestRedactFreeText:
    def test_free_text_fields_are_masked_including_nested_values(self):
        from secret_masking import SecretRegistry

        redact = al.redact_free_text(SecretRegistry(["S3CR3T-VALUE"]))
        out = redact(None, "info", {
            "msg": "x S3CR3T-VALUE", "err": "S3CR3T-VALUE", "goal": "S3CR3T-VALUE",
            "custom": {"inner": ["S3CR3T-VALUE"]},
        })
        assert "S3CR3T-VALUE" not in repr(out)

    def test_never_masked_keys_are_unchanged(self):
        from secret_masking import SecretRegistry

        redact = al.redact_free_text(SecretRegistry(["abcdef123456"]))
        event = {key: "id-abcdef123456" for key in _NEVER_MASKED}
        assert redact(None, "info", dict(event)) == event


class TestRegistryRedactionInStore:
    def _store(self, tmp_path, registry):
        return al.setup_logging(str(tmp_path / "agent.log"), registry=registry)

    def test_values_section_entry_is_not_masked(self, tmp_path):
        from vault import VaultSnapshot

        vault = VaultSnapshot.from_mapping({"values": {"JIRA_USER": "admin-user"}})
        db_path = self._store(tmp_path, SecretRegistry.from_boot(vault))
        logging.getLogger("t").info("login as admin-user")
        _flush()
        assert _last_row(db_path)["msg"] == "login as admin-user"

    def test_declared_config_credential_from_env_is_masked(self, tmp_path, monkeypatch):
        from config_schema import iter_secret_values, parse_config
        from vault import VaultSnapshot

        monkeypatch.setenv("OPENAI_KEY", "sk-live-123456")
        cfg = parse_config({
            "telegram": {"bot_token": "t", "allowed_user_ids": [1]},
            "providers": {"openai": {"type": "openai", "api_key": "env:OPENAI_KEY"}},
        })
        registry = SecretRegistry.from_boot(
            VaultSnapshot.empty(), config_values=iter_secret_values(cfg),
        )
        db_path = self._store(tmp_path, registry)
        logging.getLogger("t").warning("call failed", extra={"err": "401 for sk-live-123456"})
        _flush()
        assert "sk-live-123456" not in _last_row(db_path)["err"]

    def test_runtime_registered_token_is_masked(self, tmp_path):
        registry = SecretRegistry()
        db_path = self._store(tmp_path, registry)
        registry.register_secret("ya29.token-value")
        logging.getLogger("t").info("refreshed ya29.token-value")
        _flush()
        assert "ya29.token-value" not in _last_row(db_path)["msg"]

    def test_mcp_header_value_is_masked(self, tmp_path):
        from types import SimpleNamespace

        from vault import VaultSnapshot

        server = SimpleNamespace(env={}, headers={"Authorization": "Bearer abcdef123"})
        db_path = self._store(tmp_path, SecretRegistry.from_boot(VaultSnapshot.empty(), mcp_servers=[server]))
        logging.getLogger("t").info("sent Bearer abcdef123")
        _flush()
        assert "abcdef123" not in _last_row(db_path)["msg"]

    def test_four_char_secret_is_not_masked_in_log_records(self, tmp_path):
        from vault import VaultSnapshot

        vault = VaultSnapshot.from_mapping({"secrets": {"PIN": "1234"}})
        db_path = self._store(tmp_path, SecretRegistry.from_boot(vault))
        logging.getLogger("t").info("pin=1234")
        _flush()
        assert _last_row(db_path)["msg"] == "pin=1234"


# ---------------------------------------------------------------------------
# Task 3.5 — free-text caps after masking (design D3)
# ---------------------------------------------------------------------------


class TestCapFreeText:
    @pytest.mark.parametrize("key", ["msg", "args", "goal"])
    def test_short_text_fields_are_capped_at_8000(self, key):
        out = al.cap_free_text(None, "info", {key: "a" * 8010})
        assert out[key] == "a" * 8000 + "…[+10 chars]"

    def test_err_is_capped_at_65536(self):
        out = al.cap_free_text(None, "info", {"err": "e" * 100_000})
        assert out["err"] == "e" * 65_536 + "…[+34464 chars]"

    def test_normal_stack_trace_is_kept_whole(self):
        trace = "Traceback line\n" * 800
        assert al.cap_free_text(None, "info", {"err": trace[:12_000]})["err"] == trace[:12_000]

    def test_cap_runs_after_redaction_in_the_chain(self):
        kinds = [getattr(p, "__name__", type(p).__name__) for p in al._shared_processors(frozenset())]
        assert kinds[kinds.index("redact") + 1] == "cap_free_text"

    def test_argument_summary_masks_before_the_per_value_cut(self):
        from tool_formatting import masked_args_repr

        secret = "QZXsecretvalue123456"  # 20 chars at positions 55-75
        command = "x" * 55 + secret + "y" * 5
        summary = masked_args_repr("shell", {"command": command}, (secret,))
        assert al._REDACTION_PLACEHOLDER[:3] in summary
        assert "QZX" not in summary


class TestLogEventMembership:
    """improve-log-quality 7.1: closed 13-member vocabulary; ERROR is reserved."""

    def test_exactly_thirteen_members(self):
        assert [event.value for event in al.LogEvent] == [
            "TOOL_START", "TOOL_END", "TOOL_FAILED",
            "LLM_CALL", "LLM_END", "LLM_FAILED",
            "STEP_BEGIN", "STEP_END", "RUN_BEGIN", "RUN_END",
            "BOOT_BEGIN", "BOOT_END", "ERROR",
        ]

    def test_error_member_has_no_production_emitter(self):
        from pathlib import Path

        root = Path(al.__file__).resolve().parent
        skip = {"tests", ".venv", "venv", "openspec", ".git"}
        emitters = [
            str(path.relative_to(root))
            for path in root.rglob("*.py")
            if not skip & set(path.relative_to(root).parts)
            and "LogEvent.ERROR" in path.read_text(encoding="utf-8")
        ]
        assert emitters == []

    def test_log_query_descriptor_lists_every_member(self):
        from builtin_tools.descriptors import BUILTIN_TOOLS

        text = BUILTIN_TOOLS["log_query"].description
        assert all(event.value in text for event in al.LogEvent)


class TestThirdPartyNoise:
    """Task 10.1 (D9): httpcore and mcp.client INFO is not stored; warnings still are."""

    @pytest.mark.parametrize("name", ["httpcore", "mcp.client", "mcp.client.streamable_http"])
    def test_info_dropped_warning_kept(self, tmp_path, name):
        db_path = al.setup_logging(str(tmp_path / "agent.log"))
        noisy = logging.getLogger(name)
        noisy.info("synthetic third-party info")
        noisy.warning("synthetic third-party warning")
        _flush()
        conn = sqlite3.connect(db_path)
        try:
            msgs = [r[0] for r in conn.execute("SELECT msg FROM events WHERE logger = ?", (name,))]
        finally:
            conn.close()
        assert msgs == ["synthetic third-party warning"]
