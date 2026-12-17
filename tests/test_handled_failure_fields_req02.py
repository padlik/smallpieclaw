"""improve-log-quality review fixes REQ-01/REQ-02: handled-failure records carry error_type.

REQ-01: a Telegram ``/models`` refresh logs one structured, class-only warning
per failed provider (same shape as the startup warning).
REQ-02: listed handled-failure sites carry ``error_type`` as a field, without
widening each site's privacy contract (synthetic data only).
"""

from __future__ import annotations

import asyncio
import concurrent.futures
from collections.abc import Mapping, Sequence
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from structlog.testing import capture_logs
from telegram.error import TelegramError

SECRET = "synthetic-secret-ABCDEF123456"


def _with_type(logs: Sequence[Mapping[str, Any]], prefix: str) -> Mapping[str, Any]:
    (record,) = [r for r in logs if str(r.get("event", "")).startswith(prefix)]
    assert "error_type" in record, record
    assert SECRET not in repr(record)
    return record


# --- REQ-01 -----------------------------------------------------------------

def test_models_refresh_logs_structured_warning_per_stale_provider() -> None:
    import telegram_commands as tc
    from model_registry import RefreshFailure, RefreshReport

    registry = MagicMock()
    registry.refresh.return_value = RefreshReport(
        stale_provider_ids=("a", "b"),
        error_codes=(("a", "provider_request_failed"), ("b", "discovery_failed")),
        failures=(
            RefreshFailure("a", "provider_request_failed", 401, "HTTPStatusError"),
            RefreshFailure("b", "discovery_failed", None, "RuntimeError"),
        ),
    )
    registry.view.return_value = SimpleNamespace(active_model_id=None, remembered_model_id=None)
    with capture_logs() as logs:
        asyncio.run(tc._capture_models_catalog(registry, refresh=True))

    records = [r for r in logs if str(r.get("event", "")).startswith("Model catalog refresh failed")]
    by_provider = {r["provider"]: r for r in records}
    assert set(by_provider) == {"a", "b"}
    assert by_provider["a"]["error_type"] == "provider_request_failed"
    assert by_provider["a"]["http_status"] == 401
    assert by_provider["a"]["cause"] == "HTTPStatusError"
    assert by_provider["b"]["error_type"] == "RuntimeError"
    assert by_provider["b"]["code"] == "discovery_failed"
    assert all("err" not in r and r["log_level"] == "warning" for r in records)


def test_models_refresh_unexpected_exception_is_class_only() -> None:
    import telegram_commands as tc

    registry = MagicMock()
    registry.refresh.side_effect = KeyError(SECRET)
    registry.view.return_value = SimpleNamespace(active_model_id=None, remembered_model_id=None)
    with capture_logs() as logs:
        snapshot = asyncio.run(tc._capture_models_catalog(registry, refresh=True))
    assert snapshot.refresh_failed
    record = _with_type(logs, "model catalog refresh raised")
    assert record["error_type"] == "catalog_refresh_failed"
    assert "KeyError" not in repr(record)
    assert "err" not in record


# --- REQ-02: Telegram -------------------------------------------------------

def _effort_command_update() -> SimpleNamespace:
    message = MagicMock()
    message.reply_text = AsyncMock()
    return SimpleNamespace(
        effective_user=SimpleNamespace(id=1), effective_chat=SimpleNamespace(id=10),
        effective_message=message,
    )


def test_cmd_effort_unexpected_failure_carries_error_type() -> None:
    import telegram_commands as tc

    iface = MagicMock()
    iface._is_authorized.return_value = True
    iface.model_registry.view.return_value = SimpleNamespace(active_model_id="c/m", selection_revision=1)
    iface.model_registry.set_effort.side_effect = RuntimeError(SECRET)
    with patch.object(tc, "_effort_remainder", return_value="high"), capture_logs() as logs:
        asyncio.run(tc.cmd_effort(iface, _effort_command_update(), MagicMock()))
    record = _with_type(logs, "effort selection failed unexpectedly")
    assert record["error_type"] == "RuntimeError"
    assert "err" not in record


def test_cmd_effort_unknown_registry_code_carries_error_type() -> None:
    import telegram_commands as tc
    from model_registry import ModelRegistryError

    iface = MagicMock()
    iface._is_authorized.return_value = True
    iface.model_registry.view.return_value = SimpleNamespace(active_model_id="c/m", selection_revision=1)
    iface.model_registry.set_effort.side_effect = ModelRegistryError("credential_resolution_failed")
    with patch.object(tc, "_effort_remainder", return_value="high"), capture_logs() as logs:
        asyncio.run(tc.cmd_effort(iface, _effort_command_update(), MagicMock()))
    assert _with_type(logs, "effort selection failed unexpectedly")["error_type"] == "credential_resolution_failed"


def _callback_update(data: str, *, answer_exc: BaseException | None = None) -> SimpleNamespace:
    query = MagicMock()
    query.data = data
    query.from_user = SimpleNamespace(id=1)
    query.message = SimpleNamespace(chat=SimpleNamespace(id=10), message_id=None)
    query.answer = AsyncMock(side_effect=answer_exc)
    query.edit_message_text = AsyncMock()
    return SimpleNamespace(callback_query=query, effective_chat=SimpleNamespace(id=10))


def _effort_iface(set_effort_exc: BaseException | None) -> MagicMock:
    iface = MagicMock()
    iface._is_authorized.return_value = True
    iface.effort_tokens.resolve.return_value = SimpleNamespace(
        selector="c/m", choice="high", selection_revision=1,
    )
    if set_effort_exc is not None:
        iface.model_registry.set_effort.side_effect = set_effort_exc
    else:
        iface.model_registry.set_effort.return_value = SimpleNamespace(status="saved")
    return iface


def test_cb_effort_unexpected_failure_carries_error_type() -> None:
    import telegram_callbacks as cb

    with capture_logs() as logs:
        asyncio.run(cb.cb_effort_select(_effort_iface(RuntimeError(SECRET)), _callback_update("e:x"), MagicMock()))
    record = _with_type(logs, "effort selection failed unexpectedly")
    assert record["error_type"] == "RuntimeError"
    assert "err" not in record


def test_cb_effort_ack_failure_carries_error_type() -> None:
    import telegram_callbacks as cb

    update = _callback_update("e:x", answer_exc=TelegramError(SECRET))
    with capture_logs() as logs:
        asyncio.run(cb.cb_effort_select(_effort_iface(None), update, MagicMock()))
    record = _with_type(logs, "effort selection acknowledgement failed")
    assert record["error_type"] == "TelegramError"
    assert "err" not in record


def _select_iface(exc: BaseException) -> MagicMock:
    iface = MagicMock()
    iface._is_authorized.return_value = True
    iface.model_selection_tokens.resolve.return_value = "c/m"
    iface.model_registry.select.side_effect = exc
    return iface


def test_cb_model_select_unexpected_failure_carries_error_type() -> None:
    import telegram_callbacks as cb

    with capture_logs() as logs:
        asyncio.run(cb.cb_model_select(_select_iface(RuntimeError(SECRET)), _callback_update("m:x"), MagicMock()))
    record = _with_type(logs, "model selection raised an unexpected error")
    assert record["error_type"] == "RuntimeError"
    assert "err" not in record


def test_cb_model_select_unknown_registry_code_carries_error_type() -> None:
    import telegram_callbacks as cb
    from model_registry import ModelRegistryError

    iface = _select_iface(ModelRegistryError("credential_resolution_failed"))
    with capture_logs() as logs:
        asyncio.run(cb.cb_model_select(iface, _callback_update("m:x"), MagicMock()))
    assert _with_type(logs, "model selection was rejected")["error_type"] == "credential_resolution_failed"


# --- REQ-02: MCP, scheduler, shell ------------------------------------------

def test_mcp_oauth_flow_timeout_carries_error_type(tmp_path) -> None:
    from mcp_client import MCPManager

    mgr = MCPManager(
        [{"name": "srv", "transport": "http", "url": "https://example.invalid/mcp", "oauth": {"timeout": 1}}],
        mcp_tokens_dir=tmp_path,
    )
    mgr._loop = MagicMock()
    future = MagicMock()
    future.result.side_effect = concurrent.futures.TimeoutError()

    def _fake_submit(coro, _loop):
        coro.close()
        return future

    with patch("mcp_client.asyncio.run_coroutine_threadsafe", side_effect=_fake_submit), \
         capture_logs() as logs:
        result = mgr.start_oauth_flow("srv", None)
    assert result == {"success": False, "error": "OAuth flow timed out"}
    record = _with_type(logs, "MCP OAuth flow timed out")
    assert record["error_type"] == "oauth_timeout"
    assert record["server"] == "srv"
    assert record["timeout_s"] == 1


def test_scheduler_spawn_exception_logs_fixed_error_type_only() -> None:
    import scheduler as sched_mod

    with capture_logs() as logs:
        sched_mod._log_spawn_exception("nightly")
    record = _with_type(logs, "Job spawn raised an unexpected error")
    assert record["error_type"] == "launch_failed"
    assert record["job"] == "nightly"
    assert record["log_level"] == "error"
    assert set(record) <= {"event", "log_level", "error_type", "job"}


def test_nsjail_failure_warning_carries_error_type_and_fields() -> None:
    from builtin_tools import shell

    result = {"success": False, "exit_code": 255, "error_type": "nsjail_error", "error": SECRET}
    with capture_logs() as logs:
        shell._annotate_setup_failure(result, True)
    record = _with_type(logs, "nsjail reported failure")
    assert record["error_type"] == "nsjail_error"
    assert record["exit_code"] == 255
    assert record["mode"] == "scope"
    assert "err" not in record



# --- REQ-02 follow-up: cause class when error_type is a code ----------------

def test_telegram_class_only_helpers_add_cause_when_code_differs() -> None:
    import telegram_callbacks as cb
    import telegram_commands as tc
    from model_registry import ModelRegistryError

    for helper in (tc._log_class_only, cb._log_class_only):
        with capture_logs() as logs:
            helper("probe failed", ModelRegistryError("credential_resolution_failed"))
        record = _with_type(logs, "probe failed")
        assert record["error_type"] == "credential_resolution_failed"
        assert record["cause"] == "ModelRegistryError"
        assert "err" not in record


def test_telegram_class_only_helpers_omit_cause_when_it_equals_error_type() -> None:
    import telegram_callbacks as cb
    import telegram_commands as tc

    for helper in (tc._log_class_only, cb._log_class_only):
        with capture_logs() as logs:
            helper("probe failed", RuntimeError(SECRET))
        record = _with_type(logs, "probe failed")
        assert record["error_type"] == "RuntimeError"
        assert "cause" not in record
