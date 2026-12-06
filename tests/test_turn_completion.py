"""Unit table for ``turn_completion.await_to_completion``.

Work is a plain future completed by the test, so every outcome is
deterministic; waiters are cancelled while the work is still pending.
"""

from __future__ import annotations

import asyncio
import gc
import logging

import pytest

from turn_completion import await_to_completion

_BOUND = 2.0


async def _waiter_on(work: asyncio.Future) -> asyncio.Task:
    waiter = asyncio.ensure_future(await_to_completion(work))
    await asyncio.sleep(0)  # let the waiter start waiting for the work
    return waiter


async def _cancel(waiter: asyncio.Task, times: int) -> None:
    for i in range(times):
        waiter.cancel(f"cancel-{i}")
        await asyncio.sleep(0)  # deliver each cancellation to the waiter


@pytest.mark.asyncio
async def test_result_is_returned():
    work = asyncio.get_running_loop().create_future()
    waiter = await _waiter_on(work)
    work.set_result(42)
    assert await asyncio.wait_for(waiter, _BOUND) == 42


@pytest.mark.asyncio
async def test_work_exception_propagates():
    work = asyncio.get_running_loop().create_future()
    waiter = await _waiter_on(work)
    error = ValueError("boom")
    work.set_exception(error)
    with pytest.raises(ValueError) as raised:
        await asyncio.wait_for(waiter, _BOUND)
    assert raised.value is error


@pytest.mark.asyncio
async def test_cancelled_work_propagates_cancellation():
    work = asyncio.get_running_loop().create_future()
    waiter = await _waiter_on(work)
    work.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(waiter, _BOUND)


@pytest.mark.asyncio
@pytest.mark.parametrize("times", [1, 3])
async def test_waiter_cancels_raise_first_cancellation_only_after_work_done(times):
    work = asyncio.get_running_loop().create_future()
    waiter = await _waiter_on(work)
    await _cancel(waiter, times)
    assert not waiter.done()  # still waiting for the work
    work.set_result("finished")
    with pytest.raises(asyncio.CancelledError) as raised:
        await asyncio.wait_for(waiter, _BOUND)
    assert raised.value.args == ("cancel-0",)  # the first caught instance
    assert work.result() == "finished"


@pytest.mark.asyncio
async def test_waiter_cancel_with_work_failure_logs_and_raises_cancellation(caplog):
    loop = asyncio.get_running_loop()
    unretrieved: list[dict] = []
    previous_handler = loop.get_exception_handler()
    loop.set_exception_handler(lambda _loop, context: unretrieved.append(context))
    try:
        work = loop.create_future()
        waiter = await _waiter_on(work)
        await _cancel(waiter, 1)
        with caplog.at_level(logging.WARNING, logger="turn_completion"):
            work.set_exception(RuntimeError("worker failed"))
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(waiter, _BOUND)
        (record,) = [r for r in caplog.records if r.name == "turn_completion"]
        assert record.levelno == logging.WARNING
        assert record.exc_info and isinstance(record.exc_info[1], RuntimeError)
        del work, waiter
        gc.collect()
        assert unretrieved == []
    finally:
        loop.set_exception_handler(previous_handler)


@pytest.mark.parametrize("fatal", [KeyboardInterrupt, SystemExit])
def test_fatal_base_exception_wins_over_waiter_cancellation(fatal):
    """asyncio re-raises these out of the loop, so drive a private loop."""

    started: dict[str, asyncio.Task] = {}

    async def scenario():
        work = asyncio.get_running_loop().create_future()
        waiter = started["waiter"] = await _waiter_on(work)
        await _cancel(waiter, 2)
        work.set_exception(fatal())
        await asyncio.wait_for(waiter, _BOUND)

    loop = asyncio.new_event_loop()
    try:
        with pytest.raises(fatal):
            loop.run_until_complete(scenario())
    finally:
        remaining = asyncio.all_tasks(loop)
        for task in remaining:
            task.cancel()
        loop.run_until_complete(asyncio.gather(*remaining, return_exceptions=True))
        loop.close()
    assert isinstance(started["waiter"].exception(), fatal)
