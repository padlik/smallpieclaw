"""Telegram explicit lifecycle, admission closure and transport lifetime.

drain-workers-before-teardown tasks 2.1-2.3. Only the python-telegram-bot
``Application`` boundary (network) is replaced, by :class:`_FakeApp`; the
interface's own lifecycle, gate and send tracking run for real.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import signal
import threading
from types import SimpleNamespace
from typing import Any, Callable, Optional
from unittest.mock import MagicMock

import pytest
from telegram.ext import ApplicationHandlerStop

import telegram_interface
from daemon_shutdown import DrainUnconfirmedError, ShutdownRequest
from telegram_interface import TelegramInterface

_WAIT = 10


class _FakeUpdater:
    """Updater boundary: polling is a named task that ends on stop or failure."""

    def __init__(self, app: "_FakeApp") -> None:
        self._app = app
        self.running = False
        self.started = threading.Event()
        self._end: Optional[asyncio.Event] = None
        self._fail = False
        self.task_name = telegram_interface._PTB_POLLING_TASK_NAME

    async def start_polling(self, **kwargs: Any) -> None:
        self.kwargs = kwargs
        self._app.log.append("updater.start_polling")
        self._app.hook("updater.start_polling")
        self.running = True
        self._end = asyncio.Event()
        asyncio.get_running_loop().create_task(
            self._poll(), name=self.task_name,
        )
        self.started.set()

    async def _poll(self) -> None:
        assert self._end is not None
        await self._end.wait()
        if self._fail:
            raise RuntimeError("polling aborted")

    def fail_from(self, loop: asyncio.AbstractEventLoop) -> None:
        """Make polling end unexpectedly (called from the test thread)."""
        def _fail() -> None:
            self._fail = True
            assert self._end is not None
            self._end.set()
        loop.call_soon_threadsafe(_fail)

    async def stop(self) -> None:
        self._app.log.append("updater.stop")
        self.running = False
        if self._end is not None:
            self._end.set()


class _FakeApp:
    """``telegram.ext.Application`` boundary; records lifecycle calls in order."""

    def __init__(self, hooks: dict[str, Callable[[], None]]) -> None:
        self.log: list[str] = []
        self.hooks = hooks
        self.running = False
        self.handlers: list[tuple[Any, int]] = []
        self.updater = _FakeUpdater(self)
        self.pending_handlers: set[asyncio.Future] = set()
        self.bot = SimpleNamespace(set_my_commands=self._set_commands, send_message=self._send)
        self.send_gate: Optional[Callable[[], Any]] = None
        self.stop_raises = False
        self.sends: list[dict[str, Any]] = []
        self.send_entered = threading.Event()

    def hook(self, name: str) -> None:
        if name in self.hooks:
            self.hooks[name]()

    async def _set_commands(self, commands: Any) -> None:
        del commands

    async def _send(self, **kwargs: Any) -> None:
        self.sends.append(kwargs)
        self.log.append("bot.send:entered")
        self.send_entered.set()
        if self.send_gate is not None:
            await self.send_gate()
        self.log.append("bot.send:done")

    def add_handler(self, handler: Any, group: int = 0) -> None:
        self.handlers.append((handler, group))

    def add_error_handler(self, handler: Any) -> None:
        del handler

    async def initialize(self) -> None:
        self.log.append("initialize")
        self.hook("initialize")

    async def start(self) -> None:
        self.log.append("start")
        self.running = True
        self.hook("start")

    async def stop(self) -> None:
        self.log.append("stop")
        if self.stop_raises:
            self.log.append("stop:raised")
            raise RuntimeError("application stop failed")
        # PTB awaits every in-flight update handler before stop returns.
        if self.pending_handlers:
            await asyncio.gather(*self.pending_handlers, return_exceptions=True)
        self.running = False
        self.log.append("stop:done")

    async def shutdown(self) -> None:
        self.log.append("shutdown")

    def run_polling(self, *args: Any, **kwargs: Any) -> None:
        raise AssertionError("run_polling installs PTB stop signals; it must not be used")

    def dispatch(self, update: Any, handler: Callable[..., Any]) -> asyncio.Task:
        """Process one update like PTB: the group -1 gate, then the handler, in one task."""
        async def process() -> None:
            try:
                await self.gate()(update, MagicMock())
            except ApplicationHandlerStop:
                self.log.append("update:refused")
                return
            await handler(update, MagicMock())

        task = asyncio.get_running_loop().create_task(process())
        self.pending_handlers.add(task)
        return task

    def gate(self) -> Callable[..., Any]:
        """Return the group -1 admission gate callback."""
        (gate,) = [h.callback for h, group in self.handlers if group == -1]
        return gate


class _FakeBuilder:
    def __init__(self, app: _FakeApp) -> None:
        self._app = app

    def __getattr__(self, name: str) -> Callable[..., "_FakeBuilder"]:
        return lambda *_a, **_k: self

    def build(self) -> _FakeApp:
        return self._app


class _Drain:
    """Owner-drain hooks recording order, thread and optional blocking."""

    def __init__(self, app: _FakeApp) -> None:
        self._app = app
        self.release = threading.Event()
        self.release.set()
        self.entered = threading.Event()
        self.wait_thread: Optional[threading.Thread] = None
        self.on_cancel: Callable[[], None] = lambda: None
        self.fail = False
        self.fault: Optional[BaseException] = None

    def close_admission(self) -> None:
        self._app.log.append("drain.close_admission")

    def begin_cancellation(self) -> bool:
        self._app.log.append("drain.begin_cancellation")
        self.on_cancel()
        return True

    def wait_drained(self) -> None:
        self._app.log.append("drain.wait")
        self.wait_thread = threading.current_thread()
        self.entered.set()
        assert self.release.wait(_WAIT), "owner drain never released"
        if self.fault is not None:
            raise self.fault
        if self.fail:
            self._app.log.append("drain.unconfirmed")
            raise DrainUnconfirmedError("unconfirmed")
        self._app.log.append("drain.done")


class _World:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.hooks: dict[str, Callable[[], None]] = {}
        self.app = _FakeApp(self.hooks)
        monkeypatch.setattr(
            telegram_interface, "Application",
            SimpleNamespace(builder=lambda: _FakeBuilder(self.app)),
        )
        self.stop = ShutdownRequest()
        self.handler_calls: list[str] = []
        self.iface = TelegramInterface(
            {"telegram": {"bot_token": "123:abc", "allowed_user_ids": [1]}},
            self._handler, model_registry=MagicMock(), shutdown=self.stop,
        )
        self.drain = _Drain(self.app)
        self.thread: Optional[threading.Thread] = None
        self.error: list[BaseException] = []
        self.loop_thread: Optional[threading.Thread] = None

    def _handler(self, user_id: int, text: str, *_a: Any, **_k: Any) -> str:
        self.handler_calls.append(text)
        return "answer"

    def run(self) -> None:
        """Run the full lifecycle on this thread."""
        self.loop_thread = threading.current_thread()
        self.iface.run(drain=self.drain)

    def start(self) -> None:
        def target() -> None:
            try:
                self.run()
            except BaseException as exc:  # noqa: BLE001 — re-raised by join()
                self.error.append(exc)
        self.thread = threading.Thread(target=target, daemon=True)
        self.thread.start()

    def join(self) -> None:
        assert self.thread is not None
        self.thread.join(_WAIT)
        assert not self.thread.is_alive(), "lifecycle did not finish"
        if self.error:
            raise self.error[0]

    def on_loop(self, coro: Any) -> concurrent.futures.Future:
        loop = self.iface._loop
        assert loop is not None
        return asyncio.run_coroutine_threadsafe(coro, loop)


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> _World:
    return _World(monkeypatch)


def _message_update(text: str = "hello", user_id: int = 1) -> SimpleNamespace:
    message = MagicMock()
    message.text = text

    async def edit_text(*_a: Any, **_k: Any) -> None:
        return None

    async def reply_text(*_a: Any, **_k: Any) -> Any:
        return SimpleNamespace(edit_text=edit_text, reply_text=reply_text)

    message.reply_text = reply_text
    return SimpleNamespace(
        effective_user=SimpleNamespace(id=user_id), effective_chat=SimpleNamespace(id=user_id),
        effective_message=message, callback_query=None,
    )


# ---------------------------------------------------------------------------
# 2.1 — sticky stop request and explicit lifecycle
# ---------------------------------------------------------------------------

class TestExplicitLifecycle:
    def test_stop_before_startup_starts_no_stage(self, world: _World) -> None:
        world.stop.request()
        world.run()
        assert world.app.log == [
            "drain.close_admission", "drain.begin_cancellation", "drain.wait", "drain.done",
        ]

    def test_stop_during_initialize_unwinds_only_initialization(self, world: _World) -> None:
        world.hooks["initialize"] = world.stop.request
        world.run()
        assert world.app.log == [
            "initialize", "drain.close_admission", "drain.begin_cancellation",
            "drain.wait", "drain.done", "shutdown",
        ]

    def test_stop_during_start_never_begins_polling(self, world: _World) -> None:
        world.hooks["start"] = world.stop.request
        world.run()
        assert world.app.log == [
            "initialize", "start", "drain.close_admission", "drain.begin_cancellation",
            "stop", "stop:done",
            "drain.wait", "drain.done", "shutdown",
        ]

    def test_repeated_requests_during_polling_quiesce_once(self, world: _World) -> None:
        world.start()
        assert world.app.updater.started.wait(_WAIT)
        world.stop.request()
        world.stop.request()
        world.join()
        log = world.app.log
        tail = log[log.index("updater.start_polling") + 1:]
        assert tail == [
            "drain.close_admission", "drain.begin_cancellation", "updater.stop", "stop", "stop:done",
            "drain.wait", "drain.done", "shutdown",
        ]

    def test_unexpected_polling_exit_converges_on_the_same_drain(self, world: _World) -> None:
        world.start()
        assert world.app.updater.started.wait(_WAIT)
        assert world.iface._loop is not None
        world.app.updater.fail_from(world.iface._loop)
        world.join()
        assert world.stop.requested is True
        log = world.app.log
        tail = log[log.index("updater.start_polling") + 1:]
        assert tail == [
            "drain.close_admission", "drain.begin_cancellation", "updater.stop", "stop", "stop:done",
            "drain.wait", "drain.done", "shutdown",
        ]

    def test_lifecycle_installs_no_signal_handlers(self, world: _World) -> None:
        before = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGINT)}
        world.stop.request()
        world.run()
        assert {s: signal.getsignal(s) for s in before} == before

    def test_owner_wait_runs_off_the_event_loop_thread(self, world: _World) -> None:
        world.stop.request()
        world.run()
        assert world.drain.wait_thread is not None
        assert world.drain.wait_thread is not world.loop_thread


# ---------------------------------------------------------------------------
# 2.2 — Telegram admission closure
# ---------------------------------------------------------------------------

class TestAdmissionClosure:
    def _gate(self, world: _World) -> Callable[..., Any]:
        world.iface.build()
        return world.app.gate()

    def test_gate_passes_updates_before_stop(self, world: _World) -> None:
        gate = self._gate(world)
        asyncio.run(gate(_message_update(), MagicMock()))  # no exception

    def test_gate_refuses_queued_work_after_stop(self, world: _World) -> None:
        gate = self._gate(world)
        world.stop.request()
        with pytest.raises(ApplicationHandlerStop):
            asyncio.run(gate(_message_update(), MagicMock()))

    @pytest.mark.parametrize("data", ["confirm_yes:tok", "confirm_no:tok", "subconfirm_no:tok"])
    def test_gate_lets_confirmation_answers_resolve_admitted_work(self, world: _World, data: str) -> None:
        gate = self._gate(world)
        world.stop.request()
        update = SimpleNamespace(callback_query=SimpleNamespace(data=data))
        asyncio.run(gate(update, MagicMock()))  # no exception

    @pytest.mark.parametrize("data", ["deferred_run:tok", "model:x"])
    def test_gate_refuses_other_callbacks_after_stop(self, world: _World, data: str) -> None:
        gate = self._gate(world)
        world.stop.request()
        update = SimpleNamespace(callback_query=SimpleNamespace(data=data))
        with pytest.raises(ApplicationHandlerStop):
            asyncio.run(gate(update, MagicMock()))

    def test_agent_task_after_stop_starts_no_turn(self, world: _World) -> None:
        world.stop.request()
        asyncio.run(world.iface._run_agent_task(_message_update("late"), MagicMock(), "late"))
        assert world.handler_calls == []

    def test_turn_handed_to_executor_but_not_started_observes_cancellation(self, world: _World) -> None:
        held: list[Callable[[], Any]] = []
        submitted: dict[str, asyncio.Event] = {}

        class HoldingExecutor(concurrent.futures.ThreadPoolExecutor):
            """Default executor that accepts work but runs it only when released."""

            def submit(self, fn: Callable[..., Any], /, *args: Any, **kwargs: Any) -> concurrent.futures.Future:
                future: concurrent.futures.Future = concurrent.futures.Future()

                def run() -> None:
                    try:
                        future.set_result(fn(*args, **kwargs))
                    except BaseException as exc:  # noqa: BLE001 — delivered via future
                        future.set_exception(exc)
                held.append(run)
                submitted["event"].set()  # submit() runs on the loop thread
                return future

        async def scenario() -> None:
            loop = asyncio.get_running_loop()
            submitted["event"] = asyncio.Event()
            loop.set_default_executor(HoldingExecutor())
            task = loop.create_task(
                world.iface._run_agent_task(_message_update("queued"), MagicMock(), "queued"),
            )
            await submitted["event"].wait()  # the turn is handed to the executor
            world.stop.request()
            workers = [threading.Thread(target=run) for run in held]
            for worker in workers:
                worker.start()
            await task
            for worker in workers:
                worker.join(_WAIT)

        asyncio.run(scenario())
        assert world.handler_calls == []

    def test_stop_cancels_the_running_root_agent(self, world: _World) -> None:
        agent = MagicMock()
        world.iface.agent = agent
        world.stop.request()
        world.run()
        agent.cancel.assert_called_once_with()


# ---------------------------------------------------------------------------
# 2.3 — ingress versus transport lifetime
# ---------------------------------------------------------------------------

class TestTransportLifetime:
    def test_admitted_handler_and_accepted_send_span_ingress_stop(self, world: _World) -> None:
        handler_entered, handler_release = threading.Event(), threading.Event()
        send_release: dict[str, asyncio.Event] = {}

        def blocking_handler(user_id: int, text: str, *_a: Any, **_k: Any) -> str:
            handler_entered.set()
            assert handler_release.wait(_WAIT), "root turn never cancelled"
            return "[Cancelled]"

        world.iface.agent_handler = blocking_handler
        world.iface.agent = SimpleNamespace(cancel=handler_release.set)

        async def send_gate() -> None:
            event = asyncio.Event()
            send_release["event"] = event
            await event.wait()

        world.app.send_gate = send_gate
        world.drain.release.clear()
        world.start()
        assert world.app.updater.started.wait(_WAIT)

        async def admit() -> None:
            world.app.dispatch(
                _message_update("work"),
                lambda update, ctx: world.iface._run_agent_task(update, ctx, "work"),
            )

        world.on_loop(admit()).result(_WAIT)
        assert handler_entered.wait(_WAIT)
        send = world.iface.send_message_to_users("completion")
        assert send is not None
        assert world.app.send_entered.wait(_WAIT), "accepted send never reached the bot"

        world.stop.request()
        assert world.drain.entered.wait(_WAIT)
        # Ingress stopped and admitted handlers drained; transport and loop still live.
        log = world.app.log
        assert log.index("updater.stop") < log.index("stop:done") < log.index("drain.wait")
        assert world.iface._loop is not None and world.iface._loop.is_running()
        assert not send.done()
        with pytest.raises(ApplicationHandlerStop):
            world.on_loop(world.app.gate()(_message_update("new"), MagicMock())).result(_WAIT)

        world.iface._loop.call_soon_threadsafe(send_release["event"].set)
        send.result(_WAIT)  # resolves while the owner drain is still blocked
        assert "drain.done" not in world.app.log

        world.drain.release.set()
        world.join()
        log = world.app.log
        assert log.index("bot.send:done") < log.index("drain.done") < log.index("shutdown")
        assert world.handler_calls == []  # the blocking handler replaced the recorder

    @pytest.mark.parametrize("kind", ["caller-cancelled", "panel"])
    def test_shutdown_waits_for_an_accepted_send_to_finish_its_cleanup(
        self, world: _World, kind: str,
    ) -> None:
        cleanup_entered = threading.Event()
        release: dict[str, asyncio.Event] = {}

        async def send_gate() -> None:
            release["cleanup"] = asyncio.Event()
            try:
                if kind == "caller-cancelled":
                    await asyncio.Event().wait()  # only the caller's cancel ends it
                else:
                    cleanup_entered.set()
            finally:
                world.app.log.append("send:cleanup:entered")
                cleanup_entered.set()
                await release["cleanup"].wait()
                world.app.log.append("send:cleanup:done")

        world.app.send_gate = send_gate
        closed = threading.Event()
        close = world.iface._close_transport

        def close_spy() -> None:
            close()
            closed.set()

        world.iface._close_transport = close_spy  # delegating spy
        world.start()
        assert world.app.updater.started.wait(_WAIT)
        loop = world.iface._loop
        assert loop is not None
        if kind == "caller-cancelled":
            proxy = world.iface.send_message_to_users("completion")
            assert proxy is not None
            assert world.app.send_entered.wait(_WAIT)
            assert proxy.cancel() is True  # e.g. an OAuth waiter giving up
        else:
            panel = telegram_interface._ProgressPanel(
                world.iface, MagicMock(), loop, _message_update(),
                SimpleNamespace(bot=world.app.bot),
            )
            panel.milestone_notify(5)
        assert cleanup_entered.wait(_WAIT), "send never reached its cleanup"

        world.stop.request()
        assert closed.wait(_WAIT)
        world.on_loop(asyncio.sleep(0)).result(_WAIT)
        assert "shutdown" not in world.app.log  # the send's cleanup is still running
        loop.call_soon_threadsafe(release["cleanup"].set)
        world.join()
        log = world.app.log
        assert log.index("send:cleanup:done") < log.index("shutdown")

    def test_send_after_transport_closed_is_refused(self, world: _World) -> None:
        world.stop.request()
        world.run()
        assert world.iface.send_message_to_users("late") is None
        assert world.app.sends == []

    def test_send_during_startup_is_refused_without_waiting(self, world: _World) -> None:
        results: list[Any] = []

        def send_from_worker() -> None:
            thread = threading.Thread(target=lambda: results.append(world.iface.send_message_to_users("early")))
            thread.start()
            thread.join(_WAIT)
            assert not thread.is_alive(), "send waited on an unavailable transport"

        world.hooks["initialize"] = lambda: (send_from_worker(), world.stop.request())
        world.run()
        assert results == [None]
        assert world.app.sends == []

    def test_confirmation_prompt_on_closed_transport_raises(self, world: _World) -> None:
        world.stop.request()
        world.run()
        with pytest.raises(RuntimeError):
            world.iface.send_subagent_confirmation_prompt("tok", "file_write", "desc")


class TestQuiesceProofs:
    def test_application_stop_failure_does_not_replace_the_handler_barrier(self, world: _World) -> None:
        handler_entered, handler_release = threading.Event(), threading.Event()

        def handler(user_id: int, text: str, *_a: Any, **_k: Any) -> str:
            handler_entered.set()
            assert handler_release.wait(_WAIT), "handler never released"
            world.app.log.append("handler:done")
            return "late"

        world.iface.agent_handler = handler
        world.app.stop_raises = True
        world.start()
        assert world.app.updater.started.wait(_WAIT)

        async def admit() -> None:
            world.app.dispatch(
                _message_update("work"),
                lambda update, ctx: world.iface._run_agent_task(update, ctx, "work"),
            )

        world.on_loop(admit()).result(_WAIT)
        assert handler_entered.wait(_WAIT)
        world.stop.request()
        world.on_loop(asyncio.sleep(0)).result(_WAIT)
        assert "stop:raised" in world.app.log
        handler_release.set()
        world.join()
        log = world.app.log
        assert log.index("handler:done") < log.index("drain.wait")

    def test_cancellation_is_requested_before_waiting_on_handlers(self, world: _World) -> None:
        """A handler waiting for a child that only stops when cancelled does not deadlock."""
        child_cancelled = threading.Event()
        world.drain.on_cancel = child_cancelled.set
        handler_entered = threading.Event()

        def handler(user_id: int, text: str, *_a: Any, **_k: Any) -> str:
            handler_entered.set()
            assert child_cancelled.wait(_WAIT), "child was never asked to cancel"
            return "[Cancelled]"

        world.iface.agent_handler = handler
        world.start()
        assert world.app.updater.started.wait(_WAIT)

        async def admit() -> None:
            world.app.dispatch(
                _message_update("work"),
                lambda update, ctx: world.iface._run_agent_task(update, ctx, "work"),
            )

        world.on_loop(admit()).result(_WAIT)
        assert handler_entered.wait(_WAIT)
        world.stop.request()
        world.join()
        log = world.app.log
        assert log.index("drain.begin_cancellation") < log.index("updater.stop")

    def test_unconfirmed_drain_holds_the_live_transport_and_never_shuts_down(self, world: _World) -> None:
        world.drain.fail = True
        world.start()
        assert world.app.updater.started.wait(_WAIT)
        world.stop.request()
        assert world.stop._unconfirmed_reported.wait(_WAIT)
        send = world.iface.send_message_to_users("cleanup callback")
        assert send is not None
        send.result(_WAIT)  # transport stays usable for still-live work
        assert "shutdown" not in world.app.log
        world.stop._unconfirmed_release.set()  # test seam: production never releases
        with pytest.raises(DrainUnconfirmedError):
            world.join()
        assert "shutdown" not in world.app.log


class TestUnexpectedDrainFault:
    def test_drain_fault_is_held_as_unconfirmed_with_a_usable_loop(self, world: _World) -> None:
        world.drain.fault = RuntimeError("can't start new thread")
        world.start()
        assert world.app.updater.started.wait(_WAIT)
        world.stop.request()
        assert world.stop._unconfirmed_reported.wait(_WAIT)
        send = world.iface.send_message_to_users("cleanup callback")
        assert send is not None
        send.result(_WAIT)
        assert "shutdown" not in world.app.log
        world.stop._unconfirmed_release.set()  # test seam: production never releases
        with pytest.raises(DrainUnconfirmedError):
            world.join()
        assert "shutdown" not in world.app.log


class _PtbBot:
    """Bot boundary for a real PTB ``Updater``: no network."""

    def __init__(self, *, bootstrap_gate: Optional[threading.Event] = None) -> None:
        self.bootstrap_gate = bootstrap_gate
        self.bootstrap_entered = threading.Event()

    async def initialize(self) -> None:
        return None

    async def shutdown(self) -> None:
        return None

    async def delete_webhook(self, **_kwargs: Any) -> bool:
        self.bootstrap_entered.set()
        if self.bootstrap_gate is not None:
            await asyncio.get_running_loop().run_in_executor(None, self.bootstrap_gate.wait, _WAIT)
        return True

    async def get_updates(self, **_kwargs: Any) -> list:
        from telegram.error import InvalidToken
        raise InvalidToken("rejected")  # non-retryable: PTB aborts the polling loop


class TestRealPtbPolling:
    def _use_real_updater(self, world: _World, bot: _PtbBot) -> None:
        from telegram.ext import Updater

        updater = Updater(bot=bot, update_queue=asyncio.Queue())
        world.app.updater = updater
        initialize = world.app.initialize

        async def initialize_with_updater() -> None:
            await initialize()
            await updater.initialize()

        world.app.initialize = initialize_with_updater

    def test_polling_that_ends_immediately_converges_on_the_drain(self, world: _World) -> None:
        self._use_real_updater(world, _PtbBot())
        world.run()  # returns: no hang on a polling task that is already gone
        assert world.stop.requested is True
        assert world.app.log[-3:] == ["drain.wait", "drain.done", "shutdown"]

    def test_stop_during_bootstrap_converges_on_the_drain(self, world: _World) -> None:
        gate = threading.Event()
        bot = _PtbBot(bootstrap_gate=gate)
        self._use_real_updater(world, bot)
        world.start()
        assert bot.bootstrap_entered.wait(_WAIT)
        world.stop.request()
        gate.set()
        world.join()
        assert world.app.log[-3:] == ["drain.wait", "drain.done", "shutdown"]

    def test_polling_starts_without_bootstrap_retries(self, world: _World) -> None:
        world.start()
        assert world.app.updater.started.wait(_WAIT)
        world.stop.request()
        world.join()
        assert world.app.updater.kwargs["bootstrap_retries"] == 0


def test_converted_drain_fault_carries_only_the_fixed_text(world: _World) -> None:
    from daemon_shutdown import UNCONFIRMED_ERROR

    world.drain.fault = RuntimeError("secret-bearing detail sk-should-not-leak")
    world.stop.request()
    world.stop._unconfirmed_release.set()  # do not hold: observe the raised error only
    with pytest.raises(DrainUnconfirmedError) as caught:
        world.run()
    assert str(caught.value) == UNCONFIRMED_ERROR


def test_cancellation_launch_failure_still_cancels_before_waiting_on_handlers(
    world: _World, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Real OwnerDrain whose cancellation thread cannot start; a handler waits for its child."""
    import daemon_shutdown
    from daemon_shutdown import OwnerDrain

    def refuse(thread: threading.Thread) -> None:
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(daemon_shutdown, "_start_thread", refuse)
    child_cancelled = threading.Event()
    world.drain = OwnerDrain(close=[], cancel=[child_cancelled.set], wait=[lambda: True])
    handler_entered = threading.Event()
    observed: list[bool] = []

    def handler(user_id: int, text: str, *_a: Any, **_k: Any) -> str:
        handler_entered.set()
        observed.append(child_cancelled.wait(_WAIT))  # the child stops only once cancelled
        return "[Cancelled]"

    world.iface.agent_handler = handler
    world.start()
    assert world.app.updater.started.wait(_WAIT)

    async def admit() -> None:
        world.app.dispatch(
            _message_update("work"),
            lambda update, ctx: world.iface._run_agent_task(update, ctx, "work"),
        )

    world.on_loop(admit()).result(_WAIT)
    assert handler_entered.wait(_WAIT)
    world.stop.request()
    world.join()
    assert observed == [True]
    assert world.drain.drained is True
    assert world.app.log[-1] == "shutdown"


class TestPollingObservationCompatibility:
    """The polling task name is private to PTB: a rename must not break observation."""

    @staticmethod
    def _rename(world: _World) -> None:
        world.app.updater.task_name = "SomeFuturePTB:polling"

    @staticmethod
    def _stop_requested_after_serve_step(world: _World) -> bool:
        """Read the stop flag after the serve task's post-polling step ran."""
        async def probe() -> bool:
            await asyncio.sleep(0)
            return world.stop.requested

        assert world.iface._loop is not None
        return asyncio.run_coroutine_threadsafe(probe(), world.iface._loop).result(_WAIT)

    def test_renamed_healthy_polling_keeps_serving(self, world: _World) -> None:
        self._rename(world)
        world.start()
        assert world.app.updater.started.wait(_WAIT)
        assert self._stop_requested_after_serve_step(world) is False
        world.stop.request()
        world.join()
        log = world.app.log
        assert log[log.index("updater.start_polling") + 1:][:3] == [
            "drain.close_admission", "drain.begin_cancellation", "updater.stop",
        ]

    def test_renamed_polling_exit_still_converges_on_the_drain(self, world: _World) -> None:
        self._rename(world)
        world.start()
        assert world.app.updater.started.wait(_WAIT)
        assert world.iface._loop is not None
        world.app.updater.fail_from(world.iface._loop)
        world.join()
        assert world.stop.requested is True
        assert world.app.log[-3:] == ["drain.wait", "drain.done", "shutdown"]
