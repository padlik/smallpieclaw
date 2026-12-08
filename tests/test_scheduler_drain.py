"""
Scheduler drain contract (drain-workers-before-teardown, tasks 1.1 and 1.2).

``close_admission()`` refuses every new dispatch (poller cron, once, ``run_now``);
``wait_drained()`` returns only after every admitted dispatch path, the poller
included, has returned: after child handoff, job-state writes and once-job
removal. Synchronisation uses ``threading.Event`` barriers only.

Only external boundaries are substituted: the file system (``tmp_path``),
notify, the spawn-capable executor and the ``schedule`` library's global
scheduler. State-write hooks wrap the real methods to hold a dispatcher at a
known point; the scheduler itself is real.
"""

from __future__ import annotations

import os
import sys
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Iterator
from unittest.mock import MagicMock

import pytest
import schedule

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from scheduler import Scheduler
from xdg import xdg_paths

_BOUND = 10.0
_SHORT = 0.05  # only used to assert that a drain is NOT yet complete


def _cron_job(tag: str, enabled: bool = True, extra: str = "") -> str:
    """Return a far-future cron job table."""
    return (
        f"[jobs.{tag}]\nenabled = {'true' if enabled else 'false'}\nschedule = \"cron\"\n"
        f"cron = \"0 4 1 1 *\"\ntask = \"write report\"\nnotify = false\n{extra}"
    )


def _once_job(tag: str) -> str:
    """Return a once job table firing at a fixed (far) time of day."""
    return (
        f"[jobs.{tag}]\nenabled = true\nschedule = \"once\"\nrun_at = \"03:17\"\n"
        f"task = \"write report\"\nnotify = false\n"
    )


class _Spawner:
    """Spawn boundary: optionally holds each call at a barrier; may finish the child fast."""

    def __init__(self) -> None:
        self.calls: list[tuple[dict, object]] = []
        self.entered = threading.Event()
        self.release = threading.Event()
        self.release.set()
        self.finish_fast = False

    def __call__(self, args: dict, options: object) -> dict:
        self.calls.append((dict(args), options))
        self.entered.set()
        assert self.release.wait(_BOUND), "spawn barrier never released"
        if self.finish_fast:
            options.finish_cb(options.job_tag)
        return {"success": True, "agent_id": f"sa-{len(self.calls)}"}


@pytest.fixture
def isolated_schedule(monkeypatch: pytest.MonkeyPatch) -> schedule.Scheduler:
    """Replace the external library's global scheduler (and its ``jobs`` alias)."""
    isolated = schedule.Scheduler()
    monkeypatch.setattr(schedule, "default_scheduler", isolated)
    monkeypatch.setattr(schedule, "jobs", isolated.jobs)
    return isolated


@pytest.fixture
def make_scheduler(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, isolated_schedule: schedule.Scheduler,
) -> Iterator[Callable[..., tuple[Scheduler, _Spawner]]]:
    """Construct a real Scheduler over *toml* with a barrier-capable spawner."""
    assert schedule.default_scheduler is isolated_schedule
    for var in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME"):
        monkeypatch.setenv(var, str(tmp_path / var.lower()))
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    paths = xdg_paths("scheduler-drain-test")
    created: list[tuple[Scheduler, _Spawner]] = []

    def _make(toml: str, enabled: bool = False) -> tuple[Scheduler, _Spawner]:
        paths.config_home.mkdir(parents=True, exist_ok=True)
        paths.state_home.mkdir(parents=True, exist_ok=True)
        paths.scheduler_config.write_text(toml, encoding="utf-8")
        sched = Scheduler(
            config={"scheduler": {"enabled": enabled}, "agent": {"long_run_warn_minutes": 0}},
            notify_fn=MagicMock(),
            agent_fn=MagicMock(),
            paths=paths,
            scheduler_config_path=str(paths.scheduler_config),
        )
        spawner = _Spawner()
        executor = MagicMock()
        executor.spawn_agent = MagicMock(side_effect=spawner)
        sched.builtin_executor = executor
        created.append((sched, spawner))
        return sched, spawner

    yield _make
    for sched, spawner in created:
        spawner.release.set()
        sched.stop()
        sched.wait_drained(_BOUND)


def _make_due(sched: Scheduler, tag: str) -> None:
    """Move *tag*'s next cron fire into the past."""
    past = (datetime.now() - timedelta(minutes=1)).isoformat()
    with sched._running_lock:
        sched._jobs_meta[tag]["_next_run"] = past
        sched._jobs_meta[tag]["_natural_next_run"] = past


# ---------------------------------------------------------------------------
# Basic contract
# ---------------------------------------------------------------------------


def test_idle_scheduler_drains_immediately(make_scheduler) -> None:
    """With nothing admitted, closing admission drains at once; closing twice is harmless."""
    sched, _ = make_scheduler(_cron_job("alpha"))
    assert sched.active_work_count() == 0
    sched.close_admission()
    sched.close_admission()
    assert sched.wait_drained(timeout=0) is True
    assert sched.active_work_count() == 0


def test_run_now_after_close_is_refused(make_scheduler) -> None:
    """``run_now`` keeps its error-dict shape and names the stopping scheduler."""
    sched, spawner = make_scheduler(_cron_job("alpha"))
    sched.close_admission()
    result = sched.run_now("alpha")
    assert result["success"] is False
    assert "scheduler is stopping" in result["error"]
    assert spawner.calls == []
    assert sched.active_work_count() == 0


def test_stop_closes_admission(make_scheduler) -> None:
    """The existing ``stop()`` closes admission for later callers."""
    sched, spawner = make_scheduler(_cron_job("alpha"))
    sched.stop()
    assert sched.run_now("alpha")["success"] is False
    assert spawner.calls == []


def test_direct_dispatch_after_close_is_refused(make_scheduler) -> None:
    """A schedule-library firing (once path) after close does not dispatch."""
    sched, spawner = make_scheduler(_once_job("once_a"))
    sched.close_admission()
    sched._run_job(tag="once_a")
    assert spawner.calls == []
    assert "once_a" in sched._jobs_meta


# ---------------------------------------------------------------------------
# run_now (task 1.2)
# ---------------------------------------------------------------------------


def test_manual_launch_racing_stop_is_tracked_until_return(make_scheduler) -> None:
    """A manual dispatch admitted before stop keeps the drain open until it returns."""
    sched, spawner = make_scheduler(_cron_job("alpha"))
    spawner.release.clear()
    assert sched.run_now("alpha") == {"success": True}
    assert spawner.entered.wait(_BOUND)

    sched.stop()  # returns without waiting for the dispatcher
    assert sched.active_work_count() == 1
    assert sched.wait_drained(timeout=_SHORT) is False

    spawner.release.set()
    assert sched.wait_drained(timeout=_BOUND) is True
    assert sched.active_work_count() == 0


def test_run_now_launch_failure_rolls_back(make_scheduler, monkeypatch) -> None:
    """If the dispatcher thread cannot start, the admission is rolled back."""
    sched, spawner = make_scheduler(_cron_job("alpha"))

    class _NoStart(threading.Thread):
        def start(self) -> None:
            raise RuntimeError("can't start new thread")

    monkeypatch.setattr("scheduler.threading.Thread", _NoStart)
    result = sched.run_now("alpha")
    assert result["success"] is False
    assert sched.active_work_count() == 0
    assert sched.wait_drained(timeout=0) is True


def test_manual_run_of_paused_job_still_dispatches(make_scheduler) -> None:
    """Manual runs of a paused job keep working while admission is open."""
    sched, spawner = make_scheduler(_cron_job("paused", enabled=False))
    assert sched.run_now("paused") == {"success": True}
    sched.close_admission()
    assert sched.wait_drained(timeout=_BOUND) is True
    assert len(spawner.calls) == 1


def test_overlap_skip_is_preserved_and_drains(make_scheduler) -> None:
    """A skipped overlapping run returns promptly; the held run still gates the drain."""
    sched, spawner = make_scheduler(_cron_job("alpha"))
    spawner.release.clear()
    spawner.finish_fast = False
    assert sched.run_now("alpha") == {"success": True}
    assert spawner.entered.wait(_BOUND)
    # The first run is still admitted (no finish signal yet): skip.
    sched._run_job(tag="alpha", manual=True)
    assert len(spawner.calls) == 1
    sched.close_admission()
    assert sched.wait_drained(timeout=_SHORT) is False
    spawner.release.set()
    assert sched.wait_drained(timeout=_BOUND) is True


# ---------------------------------------------------------------------------
# once dispatch (task 1.2)
# ---------------------------------------------------------------------------


def test_once_removal_after_fast_child_gates_drain(make_scheduler, monkeypatch) -> None:
    """A once dispatcher still removing its job after the child released its run is tracked."""
    sched, spawner = make_scheduler(_once_job("once_a"))
    spawner.finish_fast = True
    removing = threading.Event()
    allow_removal = threading.Event()
    real_remove = sched._remove_once_job

    def held_remove(tag: str) -> None:
        removing.set()
        assert allow_removal.wait(_BOUND)
        real_remove(tag)

    monkeypatch.setattr(sched, "_remove_once_job", held_remove)
    assert sched.run_now("once_a") == {"success": True}
    assert removing.wait(_BOUND)
    assert "once_a" not in sched._running_jobs  # the child already released its run

    sched.close_admission()
    assert sched.wait_drained(timeout=_SHORT) is False
    allow_removal.set()
    assert sched.wait_drained(timeout=_BOUND) is True
    assert "once_a" not in sched._jobs_meta  # once-job semantics preserved


# ---------------------------------------------------------------------------
# Poller and cron dispatch (task 1.1)
# ---------------------------------------------------------------------------


def _hold_poller(sched: Scheduler, monkeypatch, tag: str) -> tuple[threading.Event, threading.Event]:
    """Hold the poller at the start of its first iteration after making *tag* due."""
    at_iteration = threading.Event()
    proceed = threading.Event()
    calls = {"n": 0}

    def held() -> None:
        calls["n"] += 1
        if calls["n"] == 1:
            _make_due(sched, tag)
            at_iteration.set()
            assert proceed.wait(_BOUND)

    monkeypatch.setattr(sched, "_process_pending_commands", held)
    return at_iteration, proceed


def test_poller_is_tracked_until_it_returns(make_scheduler, monkeypatch) -> None:
    """The poller is admitted work: the drain waits for its loop to exit."""
    sched, _ = make_scheduler(_cron_job("alpha"), enabled=True)
    at_iteration, proceed = _hold_poller(sched, monkeypatch, "alpha")
    sched._jobs_meta["alpha"]["enabled"] = False  # keep the iteration dispatch-free
    sched.start()
    assert at_iteration.wait(_BOUND)
    sched.close_admission()
    assert sched.active_work_count() == 1
    assert sched.wait_drained(timeout=_SHORT) is False
    proceed.set()
    assert sched.wait_drained(timeout=_BOUND) is True


def test_cron_launch_after_close_is_refused(make_scheduler, monkeypatch) -> None:
    """A due cron job reached by the poller after stop is not dispatched."""
    sched, spawner = make_scheduler(_cron_job("alpha"), enabled=True)
    at_iteration, proceed = _hold_poller(sched, monkeypatch, "alpha")
    sched.start()
    assert at_iteration.wait(_BOUND)
    sched.close_admission()
    proceed.set()
    assert sched.wait_drained(timeout=_BOUND) is True
    assert spawner.calls == []


def test_cron_dispatcher_persisting_state_after_handoff_is_tracked(
    make_scheduler, monkeypatch,
) -> None:
    """A cron dispatcher admitted before stop is tracked through its state writes."""
    sched, spawner = make_scheduler(_cron_job("alpha"), enabled=True)
    at_iteration, proceed = _hold_poller(sched, monkeypatch, "alpha")
    spawner.release.clear()
    sched.start()
    assert at_iteration.wait(_BOUND)
    proceed.set()
    assert spawner.entered.wait(_BOUND)  # dispatcher has handed off to the child

    sched.stop()
    assert sched.wait_drained(timeout=_SHORT) is False
    assert sched.active_work_count() == 1
    spawner.release.set()
    assert sched.wait_drained(timeout=_BOUND) is True
    assert sched._jobs_meta["alpha"].get("last_run")


def test_paused_cron_job_is_not_dispatched(make_scheduler, monkeypatch) -> None:
    """A paused due cron job is still skipped by the poller and drain completes."""
    sched, spawner = make_scheduler(_cron_job("paused", enabled=False), enabled=True)
    at_iteration, proceed = _hold_poller(sched, monkeypatch, "paused")
    sched.start()
    assert at_iteration.wait(_BOUND)
    proceed.set()
    sched.stop()
    assert sched.wait_drained(timeout=_BOUND) is True
    assert spawner.calls == []


# ---------------------------------------------------------------------------
# Root sticky stop predicate
# ---------------------------------------------------------------------------


@pytest.fixture
def make_with_stop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, isolated_schedule):
    """Construct an enabled scheduler wired to a sticky stop flag."""
    assert schedule.default_scheduler is isolated_schedule
    for var in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME"):
        monkeypatch.setenv(var, str(tmp_path / var.lower()))
    paths = xdg_paths("scheduler-drain-stop-test")
    paths.config_home.mkdir(parents=True, exist_ok=True)
    paths.state_home.mkdir(parents=True, exist_ok=True)
    paths.scheduler_config.write_text(_cron_job("alpha"), encoding="utf-8")
    flag = threading.Event()
    sched = Scheduler(
        config={"scheduler": {"enabled": True}, "agent": {"long_run_warn_minutes": 0}},
        notify_fn=MagicMock(), agent_fn=MagicMock(), paths=paths,
        scheduler_config_path=str(paths.scheduler_config),
        stop_requested=flag.is_set,
    )
    spawner = _Spawner()
    sched.builtin_executor = MagicMock(spawn_agent=MagicMock(side_effect=spawner))
    yield sched, spawner, flag
    spawner.release.set()
    sched.stop()
    sched.wait_drained(_BOUND)


def test_sticky_stop_racing_first_due_cron_is_refused(make_with_stop, monkeypatch) -> None:
    """Stop requested before close_admission still refuses the first due cron dispatch."""
    sched, spawner, flag = make_with_stop
    at_iteration, proceed = _hold_poller(sched, monkeypatch, "alpha")
    sched.start()
    assert at_iteration.wait(_BOUND)
    flag.set()  # root records the stop; no close_admission yet
    proceed.set()
    assert sched.wait_drained(timeout=_BOUND) is True  # poller exits on the flag
    assert spawner.calls == []
    assert sched.run_now("alpha")["success"] is False
    sched._run_job(tag="alpha")
    assert spawner.calls == []


def test_sticky_stop_after_admit_tracks_dispatch(make_with_stop, monkeypatch) -> None:
    """A dispatch admitted before the flag stays tracked until it returns."""
    sched, spawner, flag = make_with_stop
    spawner.release.clear()
    assert sched.run_now("alpha") == {"success": True}
    assert spawner.entered.wait(_BOUND)
    flag.set()
    sched.close_admission()
    assert sched.wait_drained(timeout=_SHORT) is False
    spawner.release.set()
    assert sched.wait_drained(timeout=_BOUND) is True


def test_sticky_stop_before_start_keeps_poller_out(make_with_stop) -> None:
    """With the flag already set, start() never admits the poller or dispatches."""
    sched, spawner, flag = make_with_stop
    flag.set()
    sched.start()
    assert sched.wait_drained(timeout=_BOUND) is True
    assert spawner.calls == []
