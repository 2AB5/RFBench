"""Run coroutines from Qt slots and report failures in one place."""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Awaitable, Callable

from PySide6.QtCore import QObject, Signal

log = logging.getLogger("rfbench.gui")


class TaskErrors(QObject):
    """Emits ``failed(what, message)`` for any background task that raises."""

    failed = Signal(str, str)


errors = TaskErrors()
_tasks: set[asyncio.Task] = set()


def run(coro: Awaitable[Any], what: str = "", on_done: Callable[[Any], None] | None = None) -> asyncio.Task:
    """Schedule ``coro`` on the running loop; log and report exceptions."""
    task = asyncio.ensure_future(coro)
    _tasks.add(task)

    def done(t: asyncio.Task) -> None:
        _tasks.discard(t)
        if t.cancelled():
            return
        exc = t.exception()
        if exc is not None:
            log.error("%s failed: %s", what or "Task", exc, exc_info=exc if not hasattr(exc, "transient") else None)
            errors.failed.emit(what or "Task", str(exc))
        elif on_done is not None:
            try:
                on_done(t.result())
            except Exception:  # noqa: BLE001
                log.exception("Callback after %s failed", what)

    task.add_done_callback(done)
    return task


class Debouncer:
    """Collapse rapid calls (e.g. spin box clicks) into one coroutine run."""

    def __init__(self, delay_s: float, factory: Callable[[], Awaitable[Any]], what: str):
        self.delay_s = delay_s
        self.factory = factory
        self.what = what
        self._handle: asyncio.TimerHandle | None = None

    def trigger(self) -> None:
        if self._handle is not None:
            self._handle.cancel()
        loop = asyncio.get_event_loop()
        self._handle = loop.call_later(self.delay_s, self._fire)

    def _fire(self) -> None:
        self._handle = None
        run(self.factory(), self.what)
