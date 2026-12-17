"""Task 9.5: per-site D8 tests for scheduler write/publish/loop failures (synthetic data)."""

from __future__ import annotations

import os
import stat
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

from structlog.testing import capture_logs

import scheduler as scheduler_module
from tests.test_job_execution_log import _sched
from tests import test_scheduler_publication_failure as _pf

_trip = _pf._trip
# Reuse that module's fixtures (pytest discovers them as module attributes).
isolated_schedule = _pf.isolated_schedule
make_scheduler = _pf.make_scheduler

_PRIVATE = "private-synthetic-canary"


def _one(logs: list[dict], event: str) -> dict:
    matches = [r for r in logs if r.get("event") == event]
    assert len(matches) == 1, [r.get("event") for r in logs]
    return matches[0]


def _class_only(record: dict, error_type: str) -> None:
    assert record["error_type"] == error_type
    assert "err" not in record and _PRIVATE not in repr(record)


def test_directory_sync_failure_is_class_only(make_scheduler, monkeypatch) -> None:
    sched, _path = make_scheduler()
    real = os.fsync

    def fsync(fd: int) -> None:
        if stat.S_ISDIR(os.fstat(fd).st_mode):
            raise OSError(_PRIVATE)
        real(fd)

    monkeypatch.setattr(scheduler_module.os, "fsync", fsync)
    with capture_logs() as logs:
        sched.resume_job("paused")
    _class_only(
        _one(logs, "Could not sync the replaced scheduler file; reload is required, durability is uncertain"),
        "OSError",
    )


def test_precommit_save_failure_and_tmp_cleanup_are_class_only(make_scheduler, monkeypatch) -> None:
    sched, path = make_scheduler()
    real_replace = os.replace
    monkeypatch.setattr(
        scheduler_module.os, "replace",
        lambda s, d: (_ for _ in ()).throw(OSError(_PRIVATE)) if str(d) == str(path) else real_replace(s, d),
    )
    monkeypatch.setattr(scheduler_module.os, "remove", MagicMock(side_effect=OSError(_PRIVATE)))
    with capture_logs() as logs:
        sched.resume_job("paused")
    _class_only(_one(logs, "Could not save the scheduler file; the previous file is kept"), "OSError")
    cleanup = _one(logs, "Could not remove temporary scheduler file")
    assert cleanup["log_level"] == "debug"
    _class_only(cleanup, "OSError")


def test_directory_close_failure_is_class_only(make_scheduler, monkeypatch) -> None:
    sched, _path = make_scheduler()
    real_close = os.close

    def close(fd: int) -> None:
        directory = stat.S_ISDIR(os.fstat(fd).st_mode)
        real_close(fd)
        if directory:
            raise OSError(_PRIVATE)

    monkeypatch.setattr(scheduler_module.os, "close", close)
    with capture_logs() as logs:
        sched.resume_job("paused")
    _class_only(
        _one(logs, "Could not close scheduler directory descriptor; the established write outcome is unchanged"),
        "OSError",
    )


def test_registrations_prepare_failure_is_class_only(make_scheduler, monkeypatch) -> None:
    sched, _path = make_scheduler()
    monkeypatch.setattr(
        sched, "_replacement_registrations_locked", MagicMock(side_effect=RuntimeError(_PRIVATE))
    )
    with capture_logs() as logs:
        assert sched.resume_job("paused") is False
    record = _one(logs, "Job registrations could not be prepared; nothing was changed")
    _class_only(record, "RuntimeError")
    assert record["job"] == "paused"


def test_publication_failure_after_write_is_class_only(
    make_scheduler, monkeypatch, isolated_schedule
) -> None:
    sched, path = make_scheduler()
    with capture_logs() as logs:
        _trip(sched, path, monkeypatch, isolated_schedule.jobs, lambda: sched.resume_job("paused"))
    record = _one(logs, "Publishing the scheduler change failed after the write; a reload is required")
    assert record["error_type"] and "err" not in record
    assert record["path"] == str(path)


def test_encode_failure_records_error_type(make_scheduler, monkeypatch) -> None:
    sched, path = make_scheduler()
    monkeypatch.setattr(scheduler_module, "_encode_toml_document", lambda _doc: "x = [\n")
    with capture_logs() as logs:
        sched.resume_job("paused")
    record = _one(logs, "Not writing the scheduler file")
    assert record["error_type"] == "TOMLDecodeError" and record["path"] == str(path)
    assert isinstance(record["err"], str)


def _failing_driver(monkeypatch) -> None:
    """Real croniter for validation; only ``get_next`` (the external driver) fails."""
    from croniter import croniter as real

    def driver(expr, *args, **kwargs):
        iterator = real(expr, *args, **kwargs)
        iterator.get_next = MagicMock(side_effect=RuntimeError(_PRIVATE))
        return iterator

    monkeypatch.setattr(scheduler_module, "croniter", MagicMock(wraps=real, side_effect=driver))


def test_trigger_prepare_failure_is_class_only(make_scheduler, monkeypatch) -> None:
    sched, _path = make_scheduler()
    _failing_driver(monkeypatch)
    with capture_logs() as logs:
        sched.modify_job("alpha", {"cron": "0 6 1 1 *"})
    record = _one(logs, "Job trigger could not be prepared; nothing was changed")
    _class_only(record, "RuntimeError")
    assert record["job"] == "alpha"


def test_reload_registration_failure_is_class_only(make_scheduler, monkeypatch) -> None:
    sched, _path = make_scheduler()
    _failing_driver(monkeypatch)
    with capture_logs() as logs:
        sched.reload()
    record = _one(logs, "Job is not scheduled")
    _class_only(record, "RuntimeError")
    assert record["job"] == "alpha" and record["config_error"].startswith("Registration failed (")


def test_prune_backups_failure_records_error_type(make_scheduler, monkeypatch) -> None:
    sched, _path = make_scheduler()
    monkeypatch.setattr(scheduler_module.os, "listdir", MagicMock(side_effect=OSError("synthetic list")))
    with capture_logs() as logs:
        sched._prune_backups()
    record = _one(logs, "Could not prune scheduler backups")
    assert (record["log_level"], record["error_type"]) == ("debug", "OSError")


def test_state_directory_failure_is_class_only(tmp_path, monkeypatch) -> None:
    real_mkdir = Path.mkdir

    def mkdir(self: Path, *args: object, **kwargs: object) -> None:
        if self.name == "test-agent" and "state" in str(self):
            raise OSError(_PRIVATE)
        return real_mkdir(self, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", mkdir)
    with capture_logs() as logs:
        _sched(tmp_path, monkeypatch)
    record = _one(logs, "Could not create scheduler state directory; scheduler state may not be saved")
    _class_only(record, "OSError")


def test_load_notice_send_failure_is_class_only(tmp_path, monkeypatch) -> None:
    s = _sched(tmp_path, monkeypatch)
    monkeypatch.setattr(s, "load_notice", lambda: "synthetic notice")
    s.notify = MagicMock(side_effect=RuntimeError(_PRIVATE))
    with capture_logs() as logs:
        s._send_load_notice()
    _class_only(_one(logs, "Could not send the scheduler file notice"), "RuntimeError")


def test_run_now_thread_start_failure_records_error_type(make_scheduler, monkeypatch) -> None:
    sched, _path = make_scheduler()
    monkeypatch.setattr(sched, "_launch_dispatch", MagicMock(side_effect=RuntimeError("synthetic thread")))
    with capture_logs() as logs:
        assert sched.run_now("alpha")["success"] is False
    record = _one(logs, "Job could not start its run thread")
    assert (record["log_level"], record["error_type"], record["job"]) == ("error", "RuntimeError", "alpha")


class _OneTick:
    """Stop event that ends the poller after its first wait."""

    def __init__(self) -> None:
        self._event = threading.Event()

    def is_set(self) -> bool:
        return self._event.is_set()

    def wait(self, timeout: float | None = None) -> bool:
        self._event.set()
        return True

    def set(self) -> None:
        self._event.set()


def test_loop_iteration_failure_records_error_type(tmp_path, monkeypatch) -> None:
    s = _sched(tmp_path, monkeypatch)
    s._stop_event = _OneTick()
    monkeypatch.setattr(s, "_process_pending_commands", MagicMock(side_effect=RuntimeError("synthetic tick")))
    with capture_logs() as logs:
        s._poll_until_stopped()
    record = _one(logs, "Scheduler loop iteration failed; the loop will continue")
    assert (record["log_level"], record["error_type"]) == ("error", "RuntimeError")


def test_next_run_compute_failure_records_error_type(tmp_path, monkeypatch) -> None:
    s = _sched(tmp_path, monkeypatch)
    s._stop_event = _OneTick()
    past = "2020-01-01T00:00:00"
    s._jobs_meta["nightly"] = {
        "enabled": True, "schedule_type": "cron", "cron": "0 2 * * *",
        "_next_run": past, "_natural_next_run": past,
    }
    monkeypatch.setattr(s, "_launch_dispatch", MagicMock(return_value=True))
    monkeypatch.setattr(scheduler_module, "croniter", MagicMock(side_effect=ValueError("synthetic cron")))
    with capture_logs() as logs:
        s._poll_until_stopped()
    record = _one(logs, "Could not compute next_run")
    assert (record["error_type"], record["job"]) == ("ValueError", "nightly")


def test_long_running_notice_failure_records_error_type(tmp_path, monkeypatch) -> None:
    import sub_agent_registry

    s = _sched(tmp_path, monkeypatch)
    s._warn_minutes = 1
    record_ = SimpleNamespace(
        agent_id="sa-1", elapsed_seconds=999, label="l", model="m", task_preview="t",
        elapsed_str=lambda: "16m",
    )
    monkeypatch.setattr(
        sub_agent_registry, "get_registry", lambda: SimpleNamespace(list_active=lambda: [record_])
    )
    s.notify = MagicMock(side_effect=RuntimeError("synthetic notify"))
    with capture_logs() as logs:
        s._check_long_running_agents()
    record = _one(logs, "Long-running agent notice could not be sent")
    assert (record["error_type"], record["agent_id"]) == ("RuntimeError", "sa-1")


def test_state_tmp_cleanup_failure_records_error_type(tmp_path, monkeypatch) -> None:
    s = _sched(tmp_path, monkeypatch)
    monkeypatch.setattr(scheduler_module.json, "dump", MagicMock(side_effect=TypeError(_PRIVATE)))
    monkeypatch.setattr(scheduler_module.os, "remove", MagicMock(side_effect=OSError("synthetic rm")))
    with capture_logs() as logs:
        s._save_state_locked([])
    _class_only(_one(logs, "Could not serialize scheduler state; state not saved"), "TypeError")
    cleanup = _one(logs, "Could not remove temporary state file")
    assert (cleanup["log_level"], cleanup["error_type"]) == ("debug", "OSError")



def test_running_scheduled_job_carries_job_and_run_id(tmp_path, monkeypatch) -> None:
    """Task 10.1 (D9): the kept start line correlates with the job and its run."""
    import io
    import json
    import logging

    import structlog

    import agent_logging

    s = _sched(tmp_path, monkeypatch)
    s._jobs_meta["nightly"] = {"task": "synthetic", "enabled": True, "notify": False}
    monkeypatch.setattr(scheduler_module, "_new_run_id", lambda: "run-0001")
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(structlog.stdlib.ProcessorFormatter(
        foreign_pre_chain=agent_logging._shared_processors(()),
        processors=[structlog.stdlib.ProcessorFormatter.remove_processors_meta,
                    structlog.processors.JSONRenderer()],
    ))
    sched_logger = logging.getLogger("scheduler")
    saved = (sched_logger.level, sched_logger.propagate)
    sched_logger.addHandler(handler)
    sched_logger.setLevel(logging.INFO)
    sched_logger.propagate = False
    try:
        s._run_job("nightly")
    finally:
        sched_logger.removeHandler(handler)
        sched_logger.setLevel(saved[0])
        sched_logger.propagate = saved[1]
    rows = [json.loads(line) for line in stream.getvalue().splitlines()]
    (record,) = [r for r in rows if r["msg"].startswith("Running scheduled job nightly")]
    assert (record["job"], record["job_run_id"]) == ("nightly", "run-0001")
