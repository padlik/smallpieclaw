"""Task 9.8: per-site D8 tests for best-effort Telegram callback failures (synthetic data)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from structlog.testing import capture_logs

import telegram_callbacks as cb


def _failing_query(data: str, user_id: int = 1) -> MagicMock:
    query = MagicMock()
    query.data = data
    query.from_user = SimpleNamespace(id=user_id)
    query.message = SimpleNamespace(chat=SimpleNamespace(id=10))
    for name in ("answer", "edit_message_text", "edit_message_reply_markup"):
        setattr(query, name, AsyncMock(side_effect=RuntimeError(f"synthetic {name}")))
    return query


def _iface(authorized: bool = True) -> MagicMock:
    iface = MagicMock()
    iface._is_authorized.return_value = authorized
    return iface


def _run(handler, iface, query) -> list[dict]:
    update = SimpleNamespace(callback_query=query, effective_chat=SimpleNamespace(id=10))
    with capture_logs() as logs:
        asyncio.run(handler(iface, update, MagicMock()))
    return logs


def _events(logs: list[dict]) -> dict[str, dict]:
    found: dict[str, dict] = {}
    for record in logs:
        if "error_type" in record:
            assert record["event"] not in found, record["event"]
            found[record["event"]] = record
    return found


def _assert(logs: list[dict], *expected: str) -> None:
    found = _events(logs)
    for event in expected:
        assert event in found, (event, sorted(found))
        assert found[event]["error_type"] == "RuntimeError"
        assert found[event]["err"].startswith("synthetic")


def test_unauthorized_answer_failure() -> None:
    _assert(_run(cb.cb_llm_retry, _iface(False), _failing_query("llm_retry:x")),
            "Callback authorization answer failed")


def test_ack_and_expired_llm_edit_failures() -> None:
    logs = _run(cb.cb_llm_retry, _iface(), _failing_query("llm_retry:x"))
    _assert(logs, "Callback query answer failed", "Expired LLM button edit failed")
    assert _events(logs)["Callback query answer failed"]["log_level"] == "warning"


def test_confirm_grant_bookkeeping_and_edit_failures() -> None:
    iface = _iface()
    builtin = iface.agent.builtin_executor
    builtin._pending = {"tok12345": ("write_file", {})}
    builtin._pending_confirmations.zone_paths.return_value = ("/w/a.txt",)
    iface.agent._confirmation.grant_ledger.add.side_effect = RuntimeError("synthetic grant")
    logs = _run(cb.cb_confirm, iface, _failing_query("confirm_yes:tok12345"))
    _assert(logs, "Confirmation grant bookkeeping failed", "Confirmation message edit failed")
    assert _events(logs)["Confirmation grant bookkeeping failed"]["token"] == "tok12345"
    iface.agent.resume.assert_called_once()


def test_stale_model_button_edit_failure() -> None:
    _assert(_run(cb.cb_model_switch, _iface(), _failing_query("model:x")), "Stale model button edit failed")


def test_models_refresh_edit_failures() -> None:
    iface = _iface()
    iface.model_registry = None
    _assert(_run(cb.cb_models_refresh, iface, _failing_query("models_refresh")),
            "Models catalog unavailable edit failed")
    iface.model_registry = MagicMock()
    with patch.object(cb, "_capture_models_catalog", AsyncMock(return_value=MagicMock())), \
            patch.object(cb, "_open_catalog_page_one",
                         return_value=(SimpleNamespace(text="t"), None, None)):
        _assert(_run(cb.cb_models_refresh, iface, _failing_query("models_refresh")),
                "Models catalog message edit failed")


def test_model_selection_edit_failure() -> None:
    iface = _iface()
    iface.model_selection_tokens = None
    _assert(_run(cb.cb_model_select, iface, _failing_query("msel:x")), "Model selection message edit failed")


def test_mode_switch_edit_failure() -> None:
    _assert(_run(cb.cb_mode_switch, _iface(), _failing_query("mode:nope")), "Mode switch message edit failed")


def test_deferred_failures() -> None:
    iface = _iface()
    iface._deferred_messages = {"t1": SimpleNamespace(user_id=999)}
    _assert(_run(cb.cb_deferred, iface, _failing_query("deferred_run:t1")),
            "Deferred owner-mismatch answer failed")
    iface._deferred_messages = {}
    _assert(_run(cb.cb_deferred, iface, _failing_query("deferred_discard:t2")),
            "Deferred discard message edit failed")
    iface._deferred_messages = {"t3": SimpleNamespace(
        user_id=1, source_message=SimpleNamespace(chat=SimpleNamespace(id=10)),
        task_text="synthetic", images=None,
    )}
    iface._current_deferred_token = {}
    iface._run_agent_task = AsyncMock()
    _assert(_run(cb.cb_deferred, iface, _failing_query("deferred_run:t3")), "Deferred run message edit failed")


def test_subagent_confirm_failures() -> None:
    iface = _iface()
    iface.agent = None
    _assert(_run(cb.cb_subagent_confirm, iface, _failing_query("subconfirm_yes:tokABCDEF")),
            "Sub-agent confirm unavailable answer failed")

    iface = _iface()
    iface.agent._confirmation.signal_headless_confirmation.return_value = False
    _assert(_run(cb.cb_subagent_confirm, iface, _failing_query("subconfirm_yes:tokABCDEF")),
            "Sub-agent confirm resolved message edit failed")

    iface = _iface()
    builtin = iface.agent.builtin_executor
    builtin._pending = {"tokABCDEF": ("write_file", {})}
    builtin._pending_confirmations.zone_paths.return_value = ("/w/a.txt",)
    coordinator = iface.agent._confirmation
    coordinator.grant_ledger.add.side_effect = RuntimeError("synthetic grant")

    def signal(_token, _approved, on_approved):
        on_approved()
        return True

    coordinator.signal_headless_confirmation.side_effect = signal
    _assert(_run(cb.cb_subagent_confirm, iface, _failing_query("subconfirm_yes:tokABCDEF")),
            "Sub-agent confirmation grant bookkeeping failed", "Sub-agent confirm message edit failed")


def test_job_details_answer_failure() -> None:
    iface = _iface()
    iface.scheduler = None
    logs = _run(cb.cb_job_details, iface, _failing_query("job_details:r1"))
    _assert(logs, "Job details answer failed")
    assert _events(logs)["Job details answer failed"]["log_level"] == "warning"


@pytest.mark.parametrize("success", [False, True])
def test_oauth_cancel_failures(success: bool) -> None:
    iface = _iface()
    iface.mcp_manager.cancel_oauth_flow.return_value = {"success": success, "error": "e"}
    logs = _run(cb.cb_oauth_cancel, iface, _failing_query("oauth_cancel:"))
    if success:
        _assert(logs, "OAuth cancel answer failed", "OAuth cancel reply markup removal failed")
    else:
        _assert(logs, "OAuth cancel error answer failed")


def test_models_nav_reject_answer_failure() -> None:
    _assert(_run(cb.cb_models_nav, _iface(), _failing_query("modelsnav:bad")),
            "Models navigation reject answer failed")


def test_models_nav_page_edit_failure() -> None:
    state = MagicMock()
    state.starts = [0, 5]
    query = _failing_query("modelsnav:x")
    query.answer = AsyncMock()
    query.message = SimpleNamespace(chat=SimpleNamespace(id=10), message_id=3)
    with patch("telegram_models_browse.parse_nav_callback", return_value=("tok", 1)), \
            patch("telegram_models_browse.browse_store") as store, \
            patch.object(cb, "_models_catalog_keyboard", return_value=None):
        store.return_value.lookup.return_value = state
        _assert(_run(cb.cb_models_nav, _iface(), query), "Models catalog page edit failed")
