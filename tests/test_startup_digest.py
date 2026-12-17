"""Tasks 11.1-11.3 (D11): startup warning collection, BOOT events and the digest.

Synthetic data only; Telegram is a fake bot and nothing is delivered.
"""

from __future__ import annotations

import io
import json
import logging
import sqlite3

import pytest
import structlog

import agent_logging as al
import sqlite_log

_SECRET = "SYNTHVAULTSECRET42"


@pytest.fixture(autouse=True)
def _isolate_logging():
    """Restore root handlers, structlog and the startup state after each test."""
    root = logging.getLogger()
    saved_handlers, saved_level = root.handlers[:], root.level
    structlog.contextvars.clear_contextvars()
    yield
    al.finish_startup()
    al.shutdown_log_store()
    for handler in root.handlers[:]:
        root.removeHandler(handler)
    for handler in saved_handlers:
        root.addHandler(handler)
    root.setLevel(saved_level)
    structlog.contextvars.clear_contextvars()
    structlog.reset_defaults()


def _setup(tmp_path) -> str:
    return al.setup_logging(str(tmp_path / "agent.log"), secret_values=[_SECRET], stream=io.StringIO())


def _rows(db_path: str, event_type: str) -> list[dict]:
    writer = sqlite_log._active_writer
    if writer is not None:
        writer.flush()
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute("SELECT * FROM events WHERE event_type = ? ORDER BY id", (event_type,))
        return [{**json.loads(r["extra"] or "{}"), **dict(r)} for r in rows]
    finally:
        conn.close()


# ---- 11.1 collector ----

def test_counts_warnings_and_errors(tmp_path) -> None:
    _setup(tmp_path)
    log = logging.getLogger("synthetic.startup")
    log.info("not counted")
    log.warning("w1")
    log.warning("w2")
    log.error("e1")
    log.critical("c1")
    summary = al.finish_startup()
    assert (summary.warnings, summary.errors) == (2, 2)


def test_structlog_records_are_counted(tmp_path) -> None:
    _setup(tmp_path)
    al.get_logger("synthetic.startup").warning("structured warning")
    assert al.finish_startup().warnings == 1


def test_keeps_at_most_200_records_but_counts_all(tmp_path) -> None:
    _setup(tmp_path)
    log = logging.getLogger("synthetic.startup")
    for i in range(250):
        log.warning("warning %d", i)
    summary = al.finish_startup()
    assert summary.warnings == 250
    assert len(summary.records) == 200


def test_retained_records_are_masked(tmp_path) -> None:
    _setup(tmp_path)
    logging.getLogger("synthetic.startup").warning("token %s rejected", _SECRET)
    summary = al.finish_startup()
    assert summary.records and _SECRET not in repr(summary.records)
    assert summary.records[0]["logger"] == "synthetic.startup"


def test_no_counting_after_close(tmp_path) -> None:
    db = _setup(tmp_path)
    log = logging.getLogger("synthetic.startup")
    log.warning("during startup")
    first = al.finish_startup()
    log.warning("after startup")
    assert al.finish_startup() is None
    assert first.warnings == 1
    (end,) = _rows(db, "BOOT_END")
    assert end["warnings"] == 1


def test_boot_end_fields_info_when_no_errors(tmp_path) -> None:
    db = _setup(tmp_path)
    logging.getLogger("synthetic.startup").warning("w")
    al.finish_startup()
    (end,) = _rows(db, "BOOT_END")
    assert (end["warnings"], end["errors"], end["level"]) == (1, 0, "info")
    assert isinstance(end["dur_ms"], int) and end["dur_ms"] >= 0


def test_boot_end_is_warning_when_errors(tmp_path) -> None:
    db = _setup(tmp_path)
    logging.getLogger("synthetic.startup").error("e")
    summary = al.finish_startup()
    (end,) = _rows(db, "BOOT_END")
    assert (end["errors"], end["level"]) == (1, "warning")
    assert summary.warnings == 0  # BOOT_END itself is not counted


def test_boot_begin_carries_agent_name(tmp_path) -> None:
    db = _setup(tmp_path)
    al.emit_boot_begin("synthetic-agent")
    (begin,) = _rows(db, "BOOT_BEGIN")
    assert begin["agent_name"] == "synthetic-agent"


def test_main_emits_exactly_one_boot_begin(tmp_xdg, monkeypatch) -> None:
    from tests.root_startup_harness import AGENT_NAME, RootHarness

    root = RootHarness(tmp_xdg, monkeypatch, real_logging=True)
    try:
        root.start()
        db = str(root.paths.log_store)
        begins = _rows(db, "BOOT_BEGIN")
    finally:
        root.finish_graph_hygiene()
    assert [b["agent_name"] for b in begins] == [AGENT_NAME]


# ---- 11.2 digest text ----

def _summary(records: list[tuple[str, str]], warnings: int | None = None, errors: int = 0) -> al.StartupSummary:
    rows = tuple({"logger": lg, "msg": msg, "level": "warning"} for lg, msg in records)
    return al.StartupSummary(len(records) if warnings is None else warnings, errors, rows)


def test_digest_header_and_grouping_in_first_occurrence_order() -> None:
    from telegram_formatter import format_startup_digest

    mcp = ("mcp_client", "MCP [gmail] connection failed")
    cat = ("model_registry", "Model catalog refresh failed")
    text = format_startup_digest(_summary([mcp, cat, mcp, mcp]))
    lines = text.splitlines()
    assert lines[0] == "⚠️ Started with 4 warning(s), 0 error(s)"
    assert lines[1] == "mcp_client: MCP [gmail] connection failed ×3"
    assert lines[2] == "model_registry: Model catalog refresh failed ×1"
    assert len(lines) == 3


def test_digest_header_uses_full_counts_not_retained_records() -> None:
    from telegram_formatter import format_startup_digest

    text = format_startup_digest(_summary([("a", "w")], warnings=250, errors=3))
    assert text.splitlines()[0] == "⚠️ Started with 250 warning(s), 3 error(s)"


def test_digest_lines_are_at_most_200_chars_and_keep_count() -> None:
    from telegram_formatter import format_startup_digest

    text = format_startup_digest(_summary([("big", "x" * 500)] * 2))
    line = text.splitlines()[1]
    assert len(line) <= 200 and line.endswith(" ×2")


def test_digest_lists_ten_groups_then_more() -> None:
    from telegram_formatter import format_startup_digest

    text = format_startup_digest(_summary([("lg", f"distinct warning {i}") for i in range(14)]))
    lines = text.splitlines()
    assert len(lines) == 12
    assert lines[10] == "lg: distinct warning 9 ×1"
    assert lines[11] == "…and 4 more (see logs)"


def test_clean_startup_has_no_digest() -> None:
    from telegram_formatter import format_startup_digest

    assert format_startup_digest(al.StartupSummary(0, 0, ())) is None


def test_digest_from_real_collection_is_masked(tmp_path) -> None:
    from telegram_formatter import format_startup_digest

    _setup(tmp_path)
    logging.getLogger("synthetic.startup").warning("token %s rejected", _SECRET)
    text = format_startup_digest(al.finish_startup())
    assert "synthetic.startup: token" in text and _SECRET not in text


# ---- 11.3 delivery from Telegram post-initialisation (fake bot) ----

def _post_init_iface(allowed: set[int]):
    from unittest.mock import AsyncMock

    from telegram_interface import TelegramInterface

    iface = TelegramInterface.__new__(TelegramInterface)
    iface.allowed_ids = set(allowed)
    iface._flush_tasks = set()
    iface._flush_scheduled_notices = AsyncMock()
    return iface


def _fake_app(fail_for: set[int] = frozenset(), commands_warn: bool = False):
    from unittest.mock import AsyncMock, MagicMock

    app = MagicMock()
    sent: list[int] = []

    async def send_message(chat_id, text, **_kw):
        if chat_id in fail_for:
            raise RuntimeError("synthetic delivery failure")
        sent.append(chat_id)

    app.bot.send_message = AsyncMock(side_effect=send_message)
    app.bot.set_my_commands = AsyncMock(
        side_effect=RuntimeError("synthetic registration") if commands_warn else None
    )
    return app, sent


def _run_post_init(iface, app) -> None:
    import asyncio

    async def run() -> None:
        await iface._post_init(app)
        await asyncio.gather(*list(iface._flush_tasks), return_exceptions=True)

    asyncio.run(run())


def test_post_init_counts_registration_warning(tmp_path) -> None:
    db = _setup(tmp_path)
    logging.getLogger("synthetic.startup").warning("earlier init warning")
    app, _sent = _fake_app(commands_warn=True)
    _run_post_init(_post_init_iface({7}), app)
    (end,) = _rows(db, "BOOT_END")
    assert end["warnings"] == 2


def test_finish_startup_runs_after_registration_and_notice_flush(tmp_path, monkeypatch) -> None:
    _setup(tmp_path)
    iface = _post_init_iface({7})
    app, _sent = _fake_app()
    seen: list[tuple[bool, bool]] = []
    real_finish = al.finish_startup

    def spy():
        seen.append((
            app.bot.set_my_commands.await_count == 1,
            iface._flush_scheduled_notices.await_count == 1 and not iface._flush_tasks,
        ))
        return real_finish()

    monkeypatch.setattr(al, "finish_startup", spy)
    _run_post_init(iface, app)
    assert seen == [(True, True)]


def test_digest_sent_to_each_authorized_user(tmp_path) -> None:
    _setup(tmp_path)
    logging.getLogger("synthetic.startup").warning("token %s rejected", _SECRET)
    app, sent = _fake_app()
    _run_post_init(_post_init_iface({7, 9}), app)
    assert sorted(sent) == [7, 9]
    texts = {c.kwargs["text"] for c in app.bot.send_message.call_args_list}
    (text,) = texts
    assert text.startswith("⚠️ Started with 1 warning(s), 0 error(s)") and _SECRET not in text


def test_clean_startup_sends_nothing(tmp_path) -> None:
    _setup(tmp_path)
    app, sent = _fake_app()
    _run_post_init(_post_init_iface({7}), app)
    assert sent == [] and app.bot.send_message.await_count == 0


def test_no_recipients_logs_info(tmp_path) -> None:
    db = _setup(tmp_path)
    logging.getLogger("synthetic.startup").warning("w")
    app, _sent = _fake_app()
    _run_post_init(_post_init_iface(set()), app)
    assert app.bot.send_message.await_count == 0
    _rows(db, "BOOT_END")  # flush
    conn = sqlite3.connect(db)
    try:
        levels = [r[0] for r in conn.execute(
            "SELECT level FROM events WHERE msg = 'startup digest not sent: no recipients'")]
    finally:
        conn.close()
    assert levels == ["info"]


def test_one_recipient_failure_does_not_stop_others(tmp_path) -> None:
    db = _setup(tmp_path)
    logging.getLogger("synthetic.startup").warning("w")
    app, sent = _fake_app(fail_for={7})
    _run_post_init(_post_init_iface({7, 9}), app)
    assert sent == [9]
    (end,) = _rows(db, "BOOT_END")
    assert end["warnings"] == 1
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    try:
        failures = [dict(r) for r in conn.execute(
            "SELECT * FROM events WHERE msg = 'Startup digest delivery failed'")]
        counts = [json.loads(r[0]) for r in conn.execute(
            "SELECT extra FROM events WHERE msg = 'Startup digest sent'")]
    finally:
        conn.close()
    assert [(f["level"], f["error_type"]) for f in failures] == [("warning", "RuntimeError")]
    assert [(c["recipients"], c["delivered"]) for c in counts] == [(2, 1)]


# ---- 11.3 startup that ends before Telegram post-initialisation (root harness) ----

def _root_run(tmp_xdg, monkeypatch, hold=None) -> list[dict]:
    from tests.root_startup_harness import RootHarness

    root = RootHarness(tmp_xdg, monkeypatch, real_logging=True)
    try:
        root.start(hold=hold)
        ends = _rows(str(root.paths.log_store), "BOOT_END")
    finally:
        root.finish_graph_hygiene()
    return ends


def test_early_exit_emits_boot_end_once(tmp_xdg, monkeypatch) -> None:
    """The harness Telegram never runs post-init: _run's exit ends startup itself."""
    def hold(_root) -> None:
        logging.getLogger("synthetic.startup").warning("startup warning before post-init")

    ends = _root_run(tmp_xdg, monkeypatch, hold)
    assert len(ends) == 1
    assert ends[0]["warnings"] >= 1


def test_normal_path_emits_single_boot_end(tmp_xdg, monkeypatch) -> None:
    """When post-init already finished startup, _run's exit emits nothing more."""
    def hold(_root) -> None:
        assert al.finish_startup() is not None  # what _post_init does

    ends = _root_run(tmp_xdg, monkeypatch, hold)
    assert len(ends) == 1


def test_startup_failure_before_post_init_still_stores_boot_end(tmp_xdg, monkeypatch) -> None:
    """An ordinary failure unwinds _run; BOOT_END is stored before the log store is flushed."""
    from tests.root_startup_harness import RootHarness

    def hold(_root) -> None:
        raise RuntimeError("synthetic startup failure")

    root = RootHarness(tmp_xdg, monkeypatch, real_logging=True)
    try:
        with pytest.raises(RuntimeError, match="synthetic startup failure"):
            root.start(hold=hold)
        conn = sqlite3.connect(str(root.paths.log_store))
        try:
            ends = conn.execute("SELECT COUNT(*) FROM events WHERE event_type = 'BOOT_END'").fetchone()[0]
        finally:
            conn.close()
    finally:
        root.finish_graph_hygiene()
    assert ends == 1


# ---- REQ-01: BOOT_END covers every exit from setup_logging onward ----

def _stored_boot_ends(root) -> list[dict]:
    conn = sqlite3.connect(str(root.paths.log_store))
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute("SELECT * FROM events WHERE event_type = 'BOOT_END'")]
    finally:
        conn.close()


def test_invalid_security_config_stores_boot_end(tmp_xdg, monkeypatch) -> None:
    """Invalid [security] exits before root resources exist; BOOT_END is still stored."""
    from tests import root_startup_harness as rsh

    original = rsh._config_text

    def with_conflict(workspace, **kwargs):
        return original(workspace, **kwargs) + f'\n[security]\nprohibited_dirs = ["{workspace}"]\n'

    monkeypatch.setattr(rsh, "_config_text", with_conflict)
    root = rsh.RootHarness(tmp_xdg, monkeypatch, real_logging=True)
    try:
        with pytest.raises(SystemExit) as caught:
            root.start()
        ends = _stored_boot_ends(root)
    finally:
        root.finish_graph_hygiene()
    assert caught.value.code == 1
    assert len(ends) == 1
    end = {**json.loads(ends[0]["extra"] or "{}"), **ends[0]}
    assert end["errors"] >= 1 and end["level"] == "warning"


def test_failure_before_root_resources_stores_boot_end(tmp_xdg, monkeypatch) -> None:
    """An ordinary error right after logging setup propagates and BOOT_END is stored."""
    import main as main_mod
    from tests.root_startup_harness import RootHarness

    def boom(*_args, **_kwargs):
        raise RuntimeError("synthetic early failure")

    monkeypatch.setattr(main_mod, "_load_or_create_conversation_id", boom)
    root = RootHarness(tmp_xdg, monkeypatch, real_logging=True)
    try:
        with pytest.raises(RuntimeError, match="synthetic early failure"):
            root.start()
        ends = _stored_boot_ends(root)
    finally:
        root.finish_graph_hygiene()
    assert len(ends) == 1


def test_boot_end_is_flushed_before_log_store_shutdown(tmp_xdg, monkeypatch) -> None:
    """On a fatal config exit the drain runs after BOOT_END, so BOOT_END is persisted."""
    from tests import root_startup_harness as rsh

    original = rsh._config_text
    monkeypatch.setattr(rsh, "_config_text", lambda ws, **kw: original(ws, **kw)
                        + f'\n[security]\nprohibited_dirs = ["{ws}"]\n')
    order: list[str] = []
    real_finish = al.finish_startup

    def finish_spy():
        order.append("finish_startup")
        return real_finish()

    monkeypatch.setattr(al, "finish_startup", finish_spy)
    root = rsh.RootHarness(tmp_xdg, monkeypatch, real_logging=True)
    try:
        with pytest.raises(SystemExit):
            root.start()
        order.extend(e for e in root.events if e == "log_store:shutdown")
    finally:
        root.finish_graph_hygiene()
    assert order == ["finish_startup", "log_store:shutdown"]


@pytest.mark.parametrize(("exc", "drains"), [
    (RuntimeError("synthetic"), True),
    (SystemExit(1), True),
    (SystemExit("No config found"), True),
    (SystemExit(0), False),
    (SystemExit(None), False),
    (KeyboardInterrupt(), False),
    (None, False),
])
def test_exit_flush_policy(monkeypatch, exc, drains) -> None:
    import main as main_mod

    calls: list[object] = []
    monkeypatch.setattr(al, "shutdown_log_store", lambda timeout=None: calls.append(timeout))
    result = main_mod._flush_log_store_on_safe_error(type(exc) if exc else None, exc, None)
    assert result is False
    assert calls == ([None] if drains else [])


def test_unsafe_drain_failures_keep_the_store(monkeypatch) -> None:
    import main as main_mod
    from graph_memory import GraphMemoryStopError

    calls: list[object] = []
    monkeypatch.setattr(al, "shutdown_log_store", lambda timeout=None: calls.append(timeout))
    for exc in (GraphMemoryStopError("synthetic"), main_mod.DrainUnconfirmedError("synthetic")):
        assert main_mod._flush_log_store_on_safe_error(type(exc), exc, None) is False
    assert calls == []


def test_startup_notice_flush_warning_is_counted(tmp_path) -> None:
    """A WARNING logged by the awaited startup notice flush is counted in BOOT_END."""
    db = _setup(tmp_path)

    async def flush() -> None:
        logging.getLogger("synthetic.notice").warning("startup notice delivery failed")

    iface = _post_init_iface({7})
    iface._flush_scheduled_notices = flush
    app, _sent = _fake_app()
    _run_post_init(iface, app)
    (end,) = _rows(db, "BOOT_END")
    assert end["warnings"] == 1
