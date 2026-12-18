"""One thread per instrument, with a command queue, timeouts and retries.

Vendor APIs block (opening a device takes seconds) and are not thread-safe,
so every call to an instrument goes through its :class:`InstrumentWorker`:

* commands run one at a time, in order, on the worker thread;
* each command has a deadline: if it is still queued at the deadline it is
  dropped, and callers stop waiting for it (a call already inside the DLL
  cannot be interrupted, it finishes in the background);
* transient errors (USB timeouts, lost connections) are retried with backoff;
* a *loop* (continuous sweeping) runs between commands, so changing settings
  while sweeping takes effect after the current sweep.

Use :meth:`submit` (returns a ``concurrent.futures.Future``), :meth:`call`
(``await``-able) or :meth:`call_sync`.
"""

from __future__ import annotations

import asyncio
import collections
import concurrent.futures
import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from ..instruments.base import InstrumentError

log = logging.getLogger(__name__)


class CommandTimeout(InstrumentError, TimeoutError):
    """A command did not finish (or start) before its deadline."""


class WorkerStopped(InstrumentError):
    """The worker was shut down before the command could run."""


@dataclass(frozen=True)
class RetryPolicy:
    attempts: int = 3
    initial_delay_s: float = 0.2
    backoff: float = 2.0
    max_delay_s: float = 2.0

    def should_retry(self, exc: BaseException) -> bool:
        return bool(getattr(exc, "transient", False))

    def delays(self):
        delay = self.initial_delay_s
        for _ in range(max(self.attempts - 1, 0)):
            yield delay
            delay = min(delay * self.backoff, self.max_delay_s)


NO_RETRY = RetryPolicy(attempts=1)


@dataclass
class _Job:
    fn: Callable[..., Any]
    args: tuple
    kwargs: dict
    future: concurrent.futures.Future
    deadline: float | None
    retry: RetryPolicy
    name: str
    enqueued: float = field(default_factory=time.monotonic)


@dataclass
class _Loop:
    step: Callable[[], Any]
    on_result: Callable[[Any], None]
    on_error: Callable[[BaseException], None]
    interval_s: float
    retry: RetryPolicy
    next_due: float = 0.0
    failures: int = 0


class InstrumentWorker:
    def __init__(self, name: str, *, default_timeout_s: float = 30.0,
                 default_retry: RetryPolicy = RetryPolicy()):
        self.name = name
        self.default_timeout_s = default_timeout_s
        self.default_retry = default_retry
        self._queue: collections.deque[_Job] = collections.deque()
        self._cv = threading.Condition()
        self._loop: _Loop | None = None
        self._stopping = False
        self._busy_with: str | None = None
        self._thread = threading.Thread(target=self._run, name=f"worker-{name}", daemon=True)
        self._thread.start()

    # -- public API ------------------------------------------------------------------
    def submit(self, fn: Callable[..., Any], *args: Any, timeout_s: float | None = None,
               retry: RetryPolicy | None = None, name: str | None = None,
               **kwargs: Any) -> concurrent.futures.Future:
        """Queue ``fn(*args, **kwargs)``. ``timeout_s=0`` means no deadline."""
        fut: concurrent.futures.Future = concurrent.futures.Future()
        timeout = self.default_timeout_s if timeout_s is None else timeout_s
        job = _Job(fn, args, kwargs, fut, time.monotonic() + timeout if timeout else None,
                   retry or self.default_retry, name or getattr(fn, "__name__", "command"))
        with self._cv:
            if self._stopping:
                fut.set_exception(WorkerStopped(f"{self.name}: worker stopped"))
                return fut
            self._queue.append(job)
            self._cv.notify()
        return fut

    async def call(self, fn: Callable[..., Any], *args: Any, timeout_s: float | None = None,
                   retry: RetryPolicy | None = None, name: str | None = None, **kwargs: Any) -> Any:
        """``await`` a command. Raises :class:`CommandTimeout` after ``timeout_s``."""
        timeout = self.default_timeout_s if timeout_s is None else timeout_s
        fut = self.submit(fn, *args, timeout_s=timeout, retry=retry, name=name, **kwargs)
        try:
            return await asyncio.wait_for(asyncio.wrap_future(fut), timeout or None)
        except asyncio.TimeoutError:
            fut.cancel()
            raise CommandTimeout(f"{self.name}: {name or getattr(fn, '__name__', 'command')} "
                                 f"timed out after {timeout:.1f} s") from None

    def call_sync(self, fn: Callable[..., Any], *args: Any, timeout_s: float | None = None,
                  retry: RetryPolicy | None = None, name: str | None = None, **kwargs: Any) -> Any:
        if threading.current_thread() is self._thread:
            return fn(*args, **kwargs)  # already on the worker: avoid deadlock
        timeout = self.default_timeout_s if timeout_s is None else timeout_s
        fut = self.submit(fn, *args, timeout_s=timeout, retry=retry, name=name, **kwargs)
        try:
            return fut.result(timeout or None)
        except concurrent.futures.TimeoutError:
            fut.cancel()
            raise CommandTimeout(f"{self.name}: {name or getattr(fn, '__name__', 'command')} "
                                 f"timed out after {timeout:.1f} s") from None

    def start_loop(self, step: Callable[[], Any], on_result: Callable[[Any], None],
                   on_error: Callable[[BaseException], None], *, interval_s: float = 0.0,
                   retry: RetryPolicy | None = None) -> None:
        """Run ``step()`` repeatedly between commands; results go to ``on_result``.

        Callbacks run on the worker thread: hand results to the GUI thread yourself.
        After a non-transient error (or too many transient ones) the loop stops and
        ``on_error`` is called.
        """
        with self._cv:
            self._loop = _Loop(step, on_result, on_error, interval_s, retry or self.default_retry)
            self._cv.notify()

    def stop_loop(self) -> None:
        with self._cv:
            self._loop = None

    @property
    def looping(self) -> bool:
        return self._loop is not None

    @property
    def pending(self) -> int:
        return len(self._queue)

    @property
    def busy_with(self) -> str | None:
        return self._busy_with

    def shutdown(self, timeout_s: float = 5.0) -> None:
        """Stop the loop, cancel queued commands and end the thread."""
        with self._cv:
            self._stopping = True
            self._loop = None
            while self._queue:
                job = self._queue.popleft()
                if not job.future.done():
                    job.future.set_exception(WorkerStopped(f"{self.name}: worker stopped"))
            self._cv.notify()
        if threading.current_thread() is not self._thread:
            self._thread.join(timeout_s)

    # -- worker thread ------------------------------------------------------------------
    def _run(self) -> None:
        while True:
            job: _Job | None = None
            loop: _Loop | None = None
            with self._cv:
                while True:
                    if self._queue:
                        job = self._queue.popleft()
                        break
                    if self._stopping:
                        return
                    if self._loop is not None:
                        wait = self._loop.next_due - time.monotonic()
                        if wait <= 0:
                            loop = self._loop
                            break
                        self._cv.wait(wait)
                    else:
                        self._cv.wait()
            if job is not None:
                self._run_job(job)
            elif loop is not None:
                self._run_loop_step(loop)

    def _run_job(self, job: _Job) -> None:
        if not job.future.set_running_or_notify_cancel():
            return  # cancelled by caller (e.g. timed out while waiting)
        if job.deadline is not None and time.monotonic() > job.deadline:
            job.future.set_exception(CommandTimeout(
                f"{self.name}: {job.name} expired after waiting "
                f"{time.monotonic() - job.enqueued:.1f} s in the queue"))
            return
        self._busy_with = job.name
        delays = job.retry.delays()
        try:
            while True:
                try:
                    result = job.fn(*job.args, **job.kwargs)
                except BaseException as exc:  # noqa: BLE001 - forwarded to caller
                    delay = next(delays, None) if job.retry.should_retry(exc) else None
                    out_of_time = job.deadline is not None and time.monotonic() + (delay or 0) > job.deadline
                    if delay is None or out_of_time:
                        job.future.set_exception(exc)
                        return
                    log.warning("%s: %s failed (%s); retrying in %.1f s", self.name, job.name, exc, delay)
                    time.sleep(delay)
                    continue
                job.future.set_result(result)
                return
        finally:
            self._busy_with = None

    def _run_loop_step(self, loop: _Loop) -> None:
        self._busy_with = "loop"
        try:
            result = loop.step()
        except BaseException as exc:  # noqa: BLE001
            loop.failures += 1
            delays = list(loop.retry.delays())
            if loop.retry.should_retry(exc) and loop.failures <= len(delays):
                delay = delays[loop.failures - 1]
                log.warning("%s: acquisition failed (%s); retrying in %.1f s", self.name, exc, delay)
                loop.next_due = time.monotonic() + delay
                return
            with self._cv:
                if self._loop is loop:
                    self._loop = None
            try:
                loop.on_error(exc)
            except Exception:  # noqa: BLE001
                log.exception("%s: loop error callback failed", self.name)
            return
        finally:
            self._busy_with = None
        loop.failures = 0
        loop.next_due = time.monotonic() + loop.interval_s
        with self._cv:
            still_running = self._loop is loop
        if still_running:
            try:
                loop.on_result(result)
            except Exception:  # noqa: BLE001
                log.exception("%s: loop result callback failed", self.name)
