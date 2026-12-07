"""Inbound authorization tests for TelegramInterface text and file handlers.

Synthetic, offline handler tests: allowed, known-denied and missing-sender
updates in both ``allowlist`` and ``pairing`` security modes.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from typing import Any, Optional
from unittest.mock import AsyncMock, MagicMock

import pytest

from telegram_commands import cmd_myid, cmd_pair, cmd_unpair
from telegram_interface import TelegramInterface

ALLOWED_ID = 42
DENIED_ID = 99


def _make_iface(mode: str, downloads_dir: str) -> tuple[TelegramInterface, AsyncMock]:
    """Build a real TelegramInterface with fake config; return it and its dispatch spy."""
    config = {
        "telegram": {
            "bot_token": "fake:token",
            "security_mode": mode,
            "allowed_user_ids": [ALLOWED_ID],
        }
    }
    iface = TelegramInterface(
        config,
        agent_handler=MagicMock(),
        downloads_dir=downloads_dir,
        model_registry=MagicMock(),
    )
    spy = AsyncMock()
    iface._run_agent_task = spy  # type: ignore[method-assign]
    return iface, spy


def _user(kind: str) -> Optional[MagicMock]:
    """Return a sender for ``kind`` (allowed / denied / missing)."""
    if kind == "missing":
        return None
    user = MagicMock()
    user.id = ALLOWED_ID if kind == "allowed" else DENIED_ID
    return user


def _message() -> MagicMock:
    """Return a message stub with async reply capture."""
    msg = MagicMock()
    msg.reply_text = AsyncMock(return_value=MagicMock(edit_text=AsyncMock()))
    return msg


def _update(kind: str, msg: MagicMock) -> MagicMock:
    """Wrap ``msg`` in an update from the ``kind`` sender."""
    update = MagicMock()
    update.effective_user = _user(kind)
    update.effective_message = msg
    update.effective_chat = MagicMock(id=1001)
    return update


CASES = [
    (mode, kind)
    for mode in ("allowlist", "pairing")
    for kind in ("allowed", "denied", "missing")
]
DENIAL_GUIDANCE = {
    "allowlist": "Ask the admin to add it to the allowed list.",
    "pairing": "<code>/pair &lt;token&gt;</code>",
}


@pytest.mark.parametrize(("mode", "kind"), CASES)
def test_on_message_authorization(mode: str, kind: str, tmp_path: Any, caplog: pytest.LogCaptureFixture) -> None:
    """Only allowed senders dispatch; missing senders are dropped silently."""
    downloads = str(tmp_path / "downloads")
    iface, spy = _make_iface(mode, downloads)
    msg = _message()
    msg.text = "hello agent"
    update = _update(kind, msg)
    ctx = MagicMock()
    ctx.bot.get_file = AsyncMock()

    caplog.clear()  # judge only records from the handler call, not setup
    with caplog.at_level(logging.DEBUG):
        asyncio.run(iface._on_message(update, ctx))

    if kind == "allowed":
        spy.assert_awaited_once_with(update, ctx, "hello agent")
        return
    spy.assert_not_awaited()
    ctx.bot.get_file.assert_not_awaited()
    assert not os.path.exists(downloads)
    if kind == "denied":
        msg.reply_text.assert_awaited_once()
        assert DENIAL_GUIDANCE[mode] in msg.reply_text.await_args.args[0]
    else:
        msg.reply_text.assert_not_awaited()
        _assert_drop_logged(caplog, "_on_message")


@pytest.mark.parametrize(("mode", "kind"), CASES)
def test_on_file_authorization(mode: str, kind: str, tmp_path: Any, caplog: pytest.LogCaptureFixture) -> None:
    """Only allowed senders look up, download and dispatch a captioned upload."""
    downloads = str(tmp_path / "downloads")
    iface, spy = _make_iface(mode, downloads)

    doc = MagicMock()
    doc.file_id = "doc_file_id"
    doc.file_unique_id = "docuniq"
    doc.file_name = "report.pdf"
    doc.mime_type = "application/pdf"
    msg = _message()
    msg.document = doc
    msg.photo = []
    msg.audio = msg.video = msg.voice = None
    msg.caption = "summarize this"
    update = _update(kind, msg)

    async def _download(dest: str) -> None:
        with open(dest, "wb") as fh:
            fh.write(b"fake artifact")

    tg_file = MagicMock()
    tg_file.download_to_drive = AsyncMock(side_effect=_download)
    ctx = MagicMock()
    ctx.bot.get_file = AsyncMock(return_value=tg_file)

    caplog.clear()  # judge only records from the handler call, not setup
    with caplog.at_level(logging.DEBUG):
        asyncio.run(iface._on_file(update, ctx))

    if kind == "allowed":
        dest = os.path.join(downloads, "report.pdf")
        ctx.bot.get_file.assert_awaited_once_with("doc_file_id")
        tg_file.download_to_drive.assert_awaited_once_with(dest)
        with open(dest, "rb") as fh:
            assert fh.read() == b"fake artifact"
        spy.assert_awaited_once()
        task_text = spy.await_args.args[2]
        assert "summarize this" in task_text
        assert dest in task_text
        return

    spy.assert_not_awaited()
    ctx.bot.get_file.assert_not_awaited()
    tg_file.download_to_drive.assert_not_awaited()
    assert not os.path.exists(downloads)
    if kind == "denied":
        msg.reply_text.assert_awaited_once()
        assert DENIAL_GUIDANCE[mode] in msg.reply_text.await_args.args[0]
    else:
        msg.reply_text.assert_not_awaited()
        _assert_drop_logged(caplog, "_on_file")


# ---------------------------------------------------------------------------
# Command-path and helper missing-sender cases (tasks 2.1a / 2.1b)
# ---------------------------------------------------------------------------

TARGET_ID = 77


def _assert_drop_logged(caplog: pytest.LogCaptureFixture, entry: str) -> None:
    """Assert one DEBUG drop record names ``entry`` and nothing logged at INFO+."""
    drops = [
        r for r in caplog.records
        if r.levelno == logging.DEBUG
        and "effective_user" in r.getMessage()
        and entry in r.getMessage()
    ]
    assert len(drops) == 1, [r.getMessage() for r in caplog.records]
    assert not [r for r in caplog.records if r.levelno >= logging.INFO]
MODES = ("allowlist", "pairing")


def _cmd_iface(mode: str, tmp_path: Any) -> TelegramInterface:
    """Build a real interface for command tests."""
    iface, _ = _make_iface(mode, str(tmp_path / "downloads"))
    return iface


def _cmd_ctx(args: list[str]) -> MagicMock:
    """Return a command context carrying ``args``."""
    ctx = MagicMock()
    ctx.args = args
    return ctx


def _seed_target(iface: TelegramInterface) -> None:
    """Authorize TARGET_ID and give it a pending pairing token."""
    iface.allowed_ids.add(TARGET_ID)
    iface._pending_pairs["tgt-token"] = (TARGET_ID, time.monotonic() + 300)


@pytest.mark.parametrize(("mode", "kind"), CASES)
def test_cmd_unpair_authorization(mode: str, kind: str, tmp_path: Any, caplog: pytest.LogCaptureFixture) -> None:
    """Missing senders are dropped before the denial helper or the command."""
    iface = _cmd_iface(mode, tmp_path)
    _seed_target(iface)
    helper = AsyncMock(wraps=iface._send_unauthorized)
    iface._send_unauthorized = helper  # type: ignore[method-assign]
    before_ids = set(iface.allowed_ids)
    before_pairs = dict(iface._pending_pairs)
    msg = _message()

    caplog.clear()  # judge only records from the handler call, not setup
    with caplog.at_level(logging.DEBUG):
        asyncio.run(cmd_unpair(iface, _update(kind, msg), _cmd_ctx([str(TARGET_ID)])))

    if kind == "allowed":
        assert TARGET_ID not in iface.allowed_ids
        assert "tgt-token" not in iface._pending_pairs
        return
    assert iface.allowed_ids == before_ids
    assert iface._pending_pairs == before_pairs
    if kind == "denied":
        helper.assert_awaited_once()
        msg.reply_text.assert_awaited_once()
        assert DENIAL_GUIDANCE[mode] in msg.reply_text.await_args.args[0]
    else:
        helper.assert_not_awaited()
        msg.reply_text.assert_not_awaited()
        _assert_drop_logged(caplog, "_require_auth")


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("kind", ("denied", "missing"))
def test_send_unauthorized_direct(mode: str, kind: str, tmp_path: Any, caplog: pytest.LogCaptureFixture) -> None:
    """The helper replies with mode guidance, or silently returns when senderless."""
    iface = _cmd_iface(mode, tmp_path)
    msg = _message()

    caplog.clear()  # judge only records from the handler call, not setup
    with caplog.at_level(logging.DEBUG):
        asyncio.run(iface._send_unauthorized(_update(kind, msg)))

    if kind == "missing":
        msg.reply_text.assert_not_awaited()
        _assert_drop_logged(caplog, "_send_unauthorized")
    else:
        msg.reply_text.assert_awaited_once()
        assert DENIAL_GUIDANCE[mode] in msg.reply_text.await_args.args[0]


@pytest.mark.parametrize("args", (["valid-token"], []))
def test_cmd_pair_pairing_missing_sender(args: list[str], tmp_path: Any, caplog: pytest.LogCaptureFixture) -> None:
    """Senderless /pair neither consumes nor issues tokens and stays silent."""
    iface = _cmd_iface("pairing", tmp_path)
    iface._pending_pairs["valid-token"] = (ALLOWED_ID, time.monotonic() + 300)
    before_ids = set(iface.allowed_ids)
    before_pairs = dict(iface._pending_pairs)
    msg = _message()

    caplog.clear()  # judge only records from the handler call, not setup
    with caplog.at_level(logging.DEBUG):
        asyncio.run(cmd_pair(iface, _update("missing", msg), _cmd_ctx(args)))

    msg.reply_text.assert_not_awaited()
    assert iface.allowed_ids == before_ids
    assert iface._pending_pairs == before_pairs
    _assert_drop_logged(caplog, "cmd_pair")


def test_cmd_pair_pairing_authorized_issues_token(tmp_path: Any) -> None:
    """An authorized sender without args receives a new token."""
    iface = _cmd_iface("pairing", tmp_path)
    msg = _message()

    asyncio.run(cmd_pair(iface, _update("allowed", msg), _cmd_ctx([])))

    assert len(iface._pending_pairs) == 1
    assert next(iter(iface._pending_pairs.values()))[0] == ALLOWED_ID
    msg.reply_text.assert_awaited_once()


def test_cmd_pair_pairing_known_sender_redeems(tmp_path: Any) -> None:
    """A known unauthorized sender redeeming a valid token is added."""
    iface = _cmd_iface("pairing", tmp_path)
    iface._pending_pairs["valid-token"] = (ALLOWED_ID, time.monotonic() + 300)
    msg = _message()

    asyncio.run(cmd_pair(iface, _update("denied", msg), _cmd_ctx(["valid-token"])))

    assert DENIED_ID in iface.allowed_ids
    assert "valid-token" not in iface._pending_pairs


def test_cmd_pair_pairing_known_unauthorized_denied(tmp_path: Any) -> None:
    """A known unauthorized sender without args gets pairing denial, no token."""
    iface = _cmd_iface("pairing", tmp_path)
    msg = _message()

    asyncio.run(cmd_pair(iface, _update("denied", msg), _cmd_ctx([])))

    assert iface._pending_pairs == {}
    msg.reply_text.assert_awaited_once()
    assert DENIAL_GUIDANCE["pairing"] in msg.reply_text.await_args.args[0]


@pytest.mark.parametrize("kind", ("allowed", "denied", "missing"))
def test_cmd_pair_allowlist_mode(kind: str, tmp_path: Any, caplog: pytest.LogCaptureFixture) -> None:
    """Allowlist /pair: senderless is silent; present senders see not-enabled."""
    iface = _cmd_iface("allowlist", tmp_path)
    msg = _message()

    caplog.clear()  # judge only records from the handler call, not setup
    with caplog.at_level(logging.DEBUG):
        asyncio.run(cmd_pair(iface, _update(kind, msg), _cmd_ctx([])))

    if kind == "missing":
        msg.reply_text.assert_not_awaited()
        _assert_drop_logged(caplog, "cmd_pair")
    else:
        msg.reply_text.assert_awaited_once_with("Pairing mode is not enabled.")


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("kind", ("allowed", "missing"))
def test_cmd_myid(mode: str, kind: str, tmp_path: Any, caplog: pytest.LogCaptureFixture) -> None:
    """/myid reports the sender ID, or stays silent when senderless."""
    iface = _cmd_iface(mode, tmp_path)
    msg = _message()

    caplog.clear()  # judge only records from the handler call, not setup
    with caplog.at_level(logging.DEBUG):
        asyncio.run(cmd_myid(iface, _update(kind, msg), _cmd_ctx([])))

    if kind == "missing":
        msg.reply_text.assert_not_awaited()
        _assert_drop_logged(caplog, "cmd_myid")
    else:
        msg.reply_text.assert_awaited_once()
        assert str(ALLOWED_ID) in msg.reply_text.await_args.args[0]
