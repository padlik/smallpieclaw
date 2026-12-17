"""Task 9.7: per-site D8 tests for handled agent-controller failures (synthetic data)."""

from __future__ import annotations

import logging
from unittest.mock import MagicMock, patch

import pytest
from structlog.testing import capture_logs

import agent_controller
from agent_controller import SubAgentRunner, _announce_model_handoff
from checkpoint_store import CheckpointStore
from tests.test_agent_controller_resume import (
    _active_llm,
    _controller_with_counting_factory,
    _resume_checkpoint,
)


def _one(logs: list[dict], event: str) -> dict:
    matches = [r for r in logs if r.get("event") == event]
    assert len(matches) == 1, [r.get("event") for r in logs]
    return matches[0]


def test_model_handoff_notice_failure() -> None:
    with capture_logs() as logs:
        _announce_model_handoff(MagicMock(side_effect=RuntimeError("synthetic notice")), "a/m", "b/m")
    record = _one(logs, "Resume model-handoff notice could not be delivered")
    assert (record["error_type"], record["err"]) == ("RuntimeError", "synthetic notice")


def test_checkpoint_ownership_failure(make_agent_controller) -> None:
    store = MagicMock()
    store.acquire_owner.side_effect = RuntimeError("synthetic owner")
    controller = make_agent_controller(checkpoint_store=store)
    with capture_logs() as logs:
        result = controller.run("goal")
    assert result.startswith("❌ Checkpoint ownership could not be acquired")
    record = _one(logs, "Checkpoint ownership could not be acquired")
    assert (record["error_type"], record["err"]) == ("RuntimeError", "synthetic owner")


def test_malformed_resume_checkpoint(tmp_path, make_agent_controller) -> None:
    store = CheckpointStore(str(tmp_path))
    checkpoint = _resume_checkpoint()
    del checkpoint["goal_idx"]
    store.save("r-strict-test", checkpoint)
    controller, _ = _controller_with_counting_factory(make_agent_controller, store)
    with patch("agent_controller.react_loop"), capture_logs() as logs:
        result = controller.run("goal", resume_from="r-strict-test")
    assert "Cannot resume checkpoint" in result
    record = _one(logs, "Cannot resume checkpoint")
    assert record["error_type"] in {"KeyError", "ValueError", "TypeError"}


def test_fallback_turn_drain_failures(make_agent_controller) -> None:
    controller = make_agent_controller(builtin_executor=MagicMock())
    supervisor = MagicMock()
    supervisor.drain_owned_children.side_effect = RuntimeError("synthetic drain")
    controller.builtin_executor._supervisor = supervisor
    with patch("agent_controller.react_loop", return_value="ok"), capture_logs() as logs:
        controller.run("goal")
    record = _one(logs, "Sub-agent turn drain failed")
    assert (record["log_level"], record["error_type"]) == ("error", "RuntimeError")

    supervisor.drain_owned_children.side_effect = None
    supervisor.drain_owned_children.return_value = ["synthetic drain error"]
    with patch("agent_controller.react_loop", return_value="ok"), capture_logs() as logs:
        controller.run("goal")
    record = _one(logs, "Sub-agent lifecycle cleanup failed")
    assert (record["error_type"], record["err"]) == ("drain_error", "synthetic drain error")


def test_run_owned_client_close_failure_while_error_propagates(make_agent_controller) -> None:
    client = _active_llm("b/model")
    client.close.side_effect = RuntimeError("synthetic close")
    controller = make_agent_controller(llm=None, run_client_factory=lambda _e: client)
    with patch("agent_controller.react_loop", side_effect=ValueError("primary")), capture_logs() as logs:
        with pytest.raises(ValueError, match="primary"):
            controller.run("goal")
    record = _one(logs, "Run-owned LLM client close failed")
    assert (record["log_level"], record["error_type"]) == ("error", "RuntimeError")


class _Stop(BaseException):
    pass


def test_summary_client_close_failure_while_error_propagates(make_agent_controller) -> None:
    client = _active_llm("b/model")
    client.chat.side_effect = _Stop()
    client.close.side_effect = RuntimeError("synthetic close")
    controller = make_agent_controller(llm=None, run_client_factory=lambda _e: client)
    with capture_logs() as logs, pytest.raises(_Stop):
        controller._summarize([{"role": "user", "content": "x"}])
    record = _one(logs, "Failed to close summary chat client while another error was propagating")
    assert record["error_type"] == "RuntimeError"


def test_reset_save_and_rotate_failures(tmp_path, make_agent_controller) -> None:
    controller = make_agent_controller(builtin_executor=MagicMock())
    controller._conversation_state_dir = str(tmp_path)
    controller.builtin_executor.conversation_id = "c-1"
    controller.short_term = MagicMock()
    with patch.object(agent_controller, "_save_conversation", side_effect=OSError("synthetic save")), \
            patch.object(agent_controller, "_load_or_create_conversation_id", side_effect=OSError("synthetic rotate")), \
            capture_logs() as logs:
        controller.working = None
        controller.reset_task(save=True)
    assert _one(logs, "Failed to save conversation on reset")["error_type"] == "OSError"
    assert _one(logs, "Failed to rotate conversation_id")["error_type"] == "OSError"


def test_summary_admission_failure_logs_safe_code_only(make_agent_controller) -> None:
    def factory(_event):
        raise agent_controller.ModelRegistryError("no_active_selection")

    controller = make_agent_controller(llm=None, run_client_factory=factory)
    controller.short_term = MagicMock()
    controller.short_term.get_messages.return_value = [
        {"role": "user", "content": "a"}, {"role": "assistant", "content": "b"},
    ]
    with capture_logs() as logs:
        controller.compress_context()
    record = _one(logs, "compress_context: summary admission failed")
    assert record["error_type"] == "no_active_selection"
    assert record["err"].startswith("model admission failed")


def test_sub_agent_runner_close_and_run_failures() -> None:
    runner = SubAgentRunner.__new__(SubAgentRunner)
    runner._log = logging.getLogger("agent").getChild("sa-d8")
    failing = MagicMock()
    failing.close.side_effect = RuntimeError("synthetic close")
    runner._llm, runner._embedding = failing, None
    with capture_logs() as logs:
        runner.close()
    record = _one(logs, "Sub-agent client close failed")
    assert (record["log_level"], record["error_type"]) == ("debug", "RuntimeError")

    runner._agent = MagicMock()
    runner._agent.run.side_effect = RuntimeError("synthetic run")
    runner._model_id, runner.context_key = "m", None
    with capture_logs() as logs, pytest.raises(RuntimeError):
        runner.run("task")
    record = _one(logs, "Sub-agent run failed")
    assert (record["log_level"], record["error_type"], record["err"]) == (
        "error", "RuntimeError", "synthetic run"
    )
    assert record["model"] == "m" and "elapsed_s" in record
