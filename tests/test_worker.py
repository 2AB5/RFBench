import asyncio
import itertools
import threading
import time

import pytest

from rfbench.core.worker import NO_RETRY, CommandTimeout, InstrumentWorker, RetryPolicy, WorkerStopped
from rfbench.instruments.base import InstrumentError

FAST_RETRY = RetryPolicy(attempts=3, initial_delay_s=0.01, backoff=1.0)


@pytest.fixture
def worker():
    w = InstrumentWorker("test", default_timeout_s=5.0, default_retry=FAST_RETRY)
    yield w
    w.shutdown()


def test_commands_run_in_order_on_one_thread(worker):
    seen = []
    futures = [worker.submit(lambda i=i: seen.append((i, threading.current_thread().name))) for i in range(20)]
    for f in futures:
        f.result(2)
    assert [i for i, _ in seen] == list(range(20))
    assert {name for _, name in seen} == {"worker-test"}


def test_transient_errors_are_retried(worker):
    calls = []

    def flaky():
        calls.append(1)
        if len(calls) < 3:
            raise InstrumentError("usb timeout", transient=True)
        return "ok"

    assert worker.call_sync(flaky) == "ok"
    assert len(calls) == 3


def test_permanent_errors_are_not_retried(worker):
    calls = []

    def broken():
        calls.append(1)
        raise InstrumentError("bad parameter")

    with pytest.raises(InstrumentError):
        worker.call_sync(broken)
    assert len(calls) == 1


def test_retries_give_up_after_attempts(worker):
    calls = []

    def always():
        calls.append(1)
        raise InstrumentError("still broken", transient=True)

    with pytest.raises(InstrumentError):
        worker.call_sync(always)
    assert len(calls) == FAST_RETRY.attempts


def test_queued_command_expires(worker):
    gate = threading.Event()
    worker.submit(gate.wait, 2.0, timeout_s=5)
    late = worker.submit(lambda: "never", timeout_s=0.05)
    time.sleep(0.15)
    gate.set()
    with pytest.raises(CommandTimeout):
        late.result(2)


def test_call_sync_times_out(worker):
    with pytest.raises(CommandTimeout):
        worker.call_sync(time.sleep, 0.5, timeout_s=0.05, retry=NO_RETRY)


async def test_async_call_and_timeout(worker):
    assert await worker.call(lambda: 42) == 42
    with pytest.raises(CommandTimeout):
        await worker.call(time.sleep, 0.5, timeout_s=0.05)


def test_loop_runs_between_commands(worker):
    results, errors = [], []
    counter = itertools.count()
    worker.start_loop(lambda: next(counter), results.append, errors.append)
    time.sleep(0.05)
    assert worker.call_sync(lambda: "cmd") == "cmd"  # commands still get through
    time.sleep(0.05)
    worker.stop_loop()
    n = len(results)
    time.sleep(0.05)
    assert n > 5 and len(results) <= n + 1 and not errors


def test_loop_retries_transient_then_stops_on_permanent(worker):
    state = {"n": 0}
    results, errors = [], []

    def step():
        state["n"] += 1
        if state["n"] == 1:
            raise InstrumentError("glitch", transient=True)
        if state["n"] == 3:
            raise InstrumentError("unplugged")
        return state["n"]

    worker.start_loop(step, results.append, errors.append)
    deadline = time.time() + 2
    while not errors and time.time() < deadline:
        time.sleep(0.01)
    assert results == [2]
    assert len(errors) == 1 and not worker.looping


def test_shutdown_cancels_pending(worker):
    gate = threading.Event()
    worker.submit(gate.wait, 1.0)
    pending = worker.submit(lambda: "x")
    worker.shutdown(timeout_s=0.01)
    gate.set()
    with pytest.raises(WorkerStopped):
        pending.result(2)
    with pytest.raises(WorkerStopped):
        worker.submit(lambda: 1).result(1)


def test_call_sync_from_worker_thread_does_not_deadlock(worker):
    assert worker.call_sync(lambda: worker.call_sync(lambda: "inner")) == "inner"


def test_async_call_runs_off_the_event_loop(worker):
    async def main():
        loop_thread = threading.current_thread()
        name = await worker.call(lambda: threading.current_thread())
        return name is not loop_thread

    assert asyncio.run(main())
