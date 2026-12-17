"""Task 9.5: D8 sweep of ``scheduler`` handled failures (synthetic data only)."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

from structlog.testing import capture_logs

import scheduler
from scheduler import JobExecutionLog, ResultNotice, _read_scheduler_file
from tests.test_job_execution_log import _sched


def _one(logs: list[dict], event: str) -> dict:
    matches = [r for r in logs if r.get("event") == event]
    assert len(matches) == 1, [r.get("event") for r in logs]
    return matches[0]


def test_unreadable_scheduler_file_records_error_type(tmp_path: Path) -> None:
    with capture_logs() as logs:
        result = _read_scheduler_file(str(tmp_path))  # a directory: IsADirectoryError
    assert result.status == "unreadable"
    record = _one(logs, "Could not read scheduler file")
    assert record["error_type"] == "IsADirectoryError"
    assert record["path"] == str(tmp_path)
    assert "err" not in record


def test_unparseable_scheduler_file_records_error_type(tmp_path: Path) -> None:
    path = tmp_path / "scheduler.toml"
    path.write_text("[jobs\nsecret-ish = 1\n")
    with capture_logs() as logs:
        assert _read_scheduler_file(str(path)).status == "unparseable"
    record = _one(logs, "Could not parse scheduler file")
    assert record["error_type"] == "TOMLDecodeError"
    assert "err" not in record


def test_job_execution_log_read_failure_records_error_type(tmp_path: Path) -> None:
    log = JobExecutionLog(str(tmp_path / "log.jsonl"))
    (tmp_path / "log.jsonl").mkdir()
    with capture_logs() as logs:
        assert log._read_entries() is None
    record = _one(logs, "JobExecutionLog: failed to read")
    assert record["error_type"] == "IsADirectoryError"


def test_job_execution_log_write_failure_records_error_type(tmp_path: Path) -> None:
    log = JobExecutionLog(str(tmp_path / "log.jsonl"))
    with patch.object(scheduler.os, "replace", side_effect=OSError("synthetic replace")):
        with capture_logs() as logs:
            assert log._write([]) is False
    record = _one(logs, "JobExecutionLog: failed to write")
    assert (record["error_type"], record["err"]) == ("OSError", "synthetic replace")


def test_unreadable_commands_record_error_type(tmp_path, monkeypatch) -> None:
    s = _sched(tmp_path, monkeypatch)
    Path(s._commands_file).parent.mkdir(parents=True, exist_ok=True)
    Path(s._commands_file).write_text("{not json")
    with capture_logs() as logs:
        s._process_pending_commands()
    record = _one(logs, "Could not read scheduler commands")
    assert record["error_type"] == "JSONDecodeError"


def test_failed_command_records_error_type_and_identity(tmp_path, monkeypatch) -> None:
    s = _sched(tmp_path, monkeypatch)
    Path(s._commands_file).parent.mkdir(parents=True, exist_ok=True)
    Path(s._commands_file).write_text(
        json.dumps([{"action": "add", "tag": "t1", "hours": "x", "task": "synthetic task text"}])
    )
    with capture_logs() as logs:
        s._process_pending_commands()
    record = _one(logs, "Error processing scheduler command")
    assert record["log_level"] == "error"
    assert (record["error_type"], record["action"], record["job"]) == ("ValueError", "add", "t1")
    assert "synthetic task text" not in repr(record)


def test_state_save_failure_records_error_type(tmp_path, monkeypatch) -> None:
    s = _sched(tmp_path, monkeypatch)
    with patch.object(scheduler.os, "replace", side_effect=OSError("synthetic save")):
        with capture_logs() as logs:
            s._save_state_locked([])
    record = _one(logs, "Could not save scheduler state")
    assert (record["error_type"], record["err"]) == ("OSError", "synthetic save")


def test_state_load_failure_records_error_type(tmp_path, monkeypatch) -> None:
    s = _sched(tmp_path, monkeypatch)
    Path(s._state_file).parent.mkdir(parents=True, exist_ok=True)
    Path(s._state_file).write_text("{not json")
    with capture_logs() as logs:
        s._load_state()
    record = _one(logs, "Could not load scheduler state")
    assert record["error_type"] == "JSONDecodeError"


def test_result_notice_delivery_failure_records_error_type(tmp_path, monkeypatch) -> None:
    s = _sched(tmp_path, monkeypatch)
    s.notify = MagicMock(side_effect=RuntimeError("synthetic notify"))
    notice = MagicMock(spec=ResultNotice)
    notice.text = "x"
    with capture_logs() as logs:
        s._deliver_result_notice(notice)
    record = _one(logs, "Could not deliver scheduled run-result notice")
    assert (record["error_type"], record["err"]) == ("RuntimeError", "synthetic notify")


def test_quiesce_failure_records_error_type(tmp_path, monkeypatch) -> None:
    s = _sched(tmp_path, monkeypatch)
    monkeypatch.setattr(scheduler.schedule.default_scheduler, "jobs", object())
    with capture_logs() as logs:
        s._quiesce_registrations_locked()
    record = _one(logs, "Could not clear the scheduled triggers; automatic runs stay refused until a reload")
    assert record["error_type"] == "TypeError"
    assert "err" not in record


_DRIVER_TEXT = "/private/driver/synthetic-driver-detail"


def test_driver_registration_failure_logs_class_only(tmp_path, monkeypatch) -> None:
    """Approved 9.5 split: an external driver fault never puts its text in ``err``."""
    from croniter import croniter as real_driver

    s = _sched(tmp_path, monkeypatch)
    meta = {"task": "t", "enabled": True, "cron": "0 2 * * *"}
    s._jobs_meta["nightly"] = meta

    def driver(expression, *args, **kwargs):
        iterator = real_driver(expression, *args, **kwargs)
        iterator.get_next = MagicMock(side_effect=ValueError(_DRIVER_TEXT))
        return iterator

    with patch("scheduler.croniter", side_effect=driver):
        with capture_logs() as logs:
            s._register_job("nightly", meta)
    (record,) = [r for r in logs if r.get("job") == "nightly"]
    assert record["error_type"] == "ValueError"
    assert "err" not in record and _DRIVER_TEXT not in repr(record)


def test_external_registration_exception_logs_class_only(tmp_path, monkeypatch) -> None:
    s = _sched(tmp_path, monkeypatch)
    meta = {"task": "t", "enabled": True, "cron": "0 2 * * *"}
    with capture_logs() as logs:
        s._registration_failed("nightly", meta, RuntimeError(_DRIVER_TEXT), with_message=False)
    (record,) = [r for r in logs if r.get("job") == "nightly"]
    assert record["error_type"] == "RuntimeError" and "err" not in record
