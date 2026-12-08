"""Shared builders for tests that drive the real Telegram runner.

The interface is a real ``TelegramInterface`` built without network I/O; only
Telegram message objects and the agent handler are substituted.  Every barrier
helper is bounded so a regression fails instead of hanging.
"""

from __future__ import annotations

import asyncio
import contextlib
import secrets
import threading
import time
from collections import deque
from typing import Any, Iterator, Optional
from unittest.mock import AsyncMock, MagicMock

BARRIER_TIMEOUT = 2.0

# User-visible busy replies, pinned here independently of production constants.
RESUME_BUSY = "⚠️ Agent is currently running. Wait for it to finish or /stop it first."
SESSION_BUSY = "⚠️ Agent is busy. Wait for the current operation to finish."


def make_real_iface(allowed_ids: Optional[set[int]] = None) -> Any:
    """Return a ``TelegramInterface`` with fake config and no real I/O."""
    from telegram_interface import TelegramInterface

    ids = allowed_ids or {42}
    iface = TelegramInterface.__new__(TelegramInterface)
    iface._config = {
        "telegram": {
            "bot_token": "fake:token",
            "security_mode": "allowlist",
            "allowed_user_ids": sorted(ids),
        }
    }
    iface.token = "fake:token"
    iface.security_mode = "allowlist"
    iface.allowed_ids = set(ids)
    iface.agent_handler = MagicMock(return_value="done")
    iface.agent_reset_fn = None
    iface.agent_compress_fn = None
    iface.agent = None
    iface.scheduler = None
    iface.tool_registry = None
    iface.llm_client = None
    iface._tool_index = None
    iface.skill_registry = None
    iface._usage_registry = None
    iface.mcp_manager = None
    iface._downloads_dir = "/tmp"
    iface._start_time = time.time()
    iface._pending_pairs = {}
    iface._session_gate = asyncio.Lock()
    iface._deferred_messages = {}
    iface._current_deferred_token = {}
    iface._pending_offers = []
    iface._verbose = False
    iface._app = None
    iface._loop = None
    iface._prompt_registry = None
    iface._notice_queue = deque()
    iface._notice_gate = asyncio.Lock()
    iface._active_turns = 0
    iface._flush_tasks = set()
    return iface


def make_update(user_id: int = 42, text: str = "hello") -> MagicMock:
    """Return an Update whose message replies succeed with an editable status."""
    msg = MagicMock()
    msg.text = text
    msg.chat = MagicMock()
    msg.reply_text = AsyncMock(return_value=MagicMock(edit_text=AsyncMock()))
    update = MagicMock()
    update.effective_user = MagicMock(id=user_id)
    update.effective_message = msg
    update.effective_chat = MagicMock(id=1001)
    return update


def make_ctx(args: Optional[list[str]] = None) -> MagicMock:
    """Return a handler context with an awaitable chat action."""
    ctx = MagicMock()
    ctx.args = list(args or [])
    ctx.bot = MagicMock()
    ctx.bot.send_chat_action = AsyncMock()
    return ctx


def make_deferred(iface: Any, user_id: int = 42, text: str = "deferred task") -> str:
    """Store a deferred entry awaiting its offer, as the busy path would."""
    from telegram_interface import _DeferredMessage

    token = secrets.token_hex(8)
    source_msg = MagicMock()
    source_msg.chat = MagicMock()
    source_msg.reply_text = AsyncMock()
    iface._deferred_messages[token] = _DeferredMessage(
        task_text=text, images=[], source_message=source_msg, user_id=user_id, token=token,
    )
    iface._current_deferred_token[user_id] = token
    iface._pending_offers.append(token)
    return token


def pause_replies(update: MagicMock, prefix: str) -> tuple[asyncio.Event, asyncio.Event]:
    """Block the update's reply starting with ``prefix`` until released."""
    reached, release = asyncio.Event(), asyncio.Event()
    original = update.effective_message.reply_text

    async def reply(text, *args, **kwargs):
        result = await original(text, *args, **kwargs)
        if text.startswith(prefix):
            reached.set()
            await asyncio.wait_for(release.wait(), BARRIER_TIMEOUT)
        return result

    update.effective_message.reply_text = AsyncMock(side_effect=reply)
    return reached, release


async def start_paused_turn(
    iface: Any, user_id: int = 42, text: str = "busy work",
) -> tuple[asyncio.Task, asyncio.Event]:
    """Start a real ordinary turn paused at "Processing" while it holds the session."""
    update = make_update(user_id, text)
    reached, release = pause_replies(update, "🔄 Processing")
    task = asyncio.create_task(iface._run_agent_task(update, make_ctx(), text))
    await asyncio.wait_for(reached.wait(), BARRIER_TIMEOUT)
    return task, release


async def drain_flush_tasks(iface: Any) -> None:
    """Await background notice flushes started by ``_end_turn``."""
    for _ in range(100):
        pending = [t for t in iface._flush_tasks if not t.done()]
        if pending:
            await asyncio.wait_for(
                asyncio.gather(*pending, return_exceptions=True), BARRIER_TIMEOUT,
            )
        await asyncio.sleep(0)  # let done-callbacks discard finished tasks
        if not iface._flush_tasks:
            return
    raise AssertionError("notice flush tasks did not drain")


def deferred_callback(token: str, user_id: int, action: str = "deferred_run") -> MagicMock:
    """Return a callback Update pressing a deferred Run/Discard button."""
    update = MagicMock()
    query = update.callback_query
    query.data = f"{action}:{token}"
    query.answer = AsyncMock()
    query.edit_message_text = AsyncMock()
    query.from_user = MagicMock(id=user_id)
    return update


def offered_token(source_message: MagicMock) -> str:
    """Return the token in the Run button of the last offer sent to a message."""
    markup = source_message.reply_text.call_args.kwargs["reply_markup"]
    return markup.inline_keyboard[0][0].callback_data.split(":", 1)[1]


def bind_session_admission(iface: Any) -> asyncio.Lock:
    """Give a mock interface the real shared-gate admission and offer helpers."""
    from telegram_interface import TelegramInterface

    iface._session_gate = asyncio.Lock()
    iface._pending_offers = []
    for name in ("_session_busy", "_admitted_session", "_detach_pending_offers", "_deliver_deferred_offers"):
        setattr(iface, name, getattr(TelegramInterface, name).__get__(iface))
    return iface._session_gate


def open_transport(iface: Any, loop: Any) -> None:
    """Put *iface*'s Telegram transport in the open state on *loop* (as ``run()`` does)."""
    import telegram_interface

    if not hasattr(iface, "_transport_lock"):
        iface._transport_lock = threading.Lock()
    for name, value in (
        ("_accepted_sends", 0), ("_send_tasks", set()), ("_sends_changed", None),
        ("_update_tasks", set()),
    ):
        if not hasattr(iface, name):
            setattr(iface, name, value)
    iface._loop = loop
    iface._transport_state = telegram_interface._TRANSPORT_OPEN


@contextlib.contextmanager
def background_loop() -> Iterator[asyncio.AbstractEventLoop]:
    """Run an event loop on a helper thread for thread-safe send tests."""
    loop = asyncio.new_event_loop()
    ready = threading.Event()

    def serve() -> None:
        asyncio.set_event_loop(loop)
        loop.call_soon(ready.set)
        loop.run_forever()

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    assert ready.wait(BARRIER_TIMEOUT), "background loop never started"
    try:
        yield loop
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(BARRIER_TIMEOUT)
        loop.close()
