"""In-process asyncio + ZeroMQ task queue and Blinker/bus notifications (replaces SqliteHuey)."""
from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass
from datetime import datetime
import threading
import time
from typing import Any, Callable

from blinker import signal

from .utils import store
from .utils.bus import bus
from .utils.log import logger
from .utils.service import GracefulExit, SHUTDOWN_EVENT

log = logger(__name__)

task_changed = signal('task-changed')

_huey = None  # kept for test/legacy attribute compatibility
_lock = threading.RLock()
_periodic: dict[str, "PeriodicRegistration"] = {}
_pending_once: deque[tuple[str, str | None, list[Any]]] = deque()
_pending_periodic: deque[str] = deque()
_busy = threading.Event()
_wakeup_lock = threading.Lock()
_wakeup_callbacks: list[Callable[[], None]] = []


@dataclass
class PeriodicRegistration:
    name: str
    validate: Callable[[datetime], bool]
    run: Callable[[], Any]

    def __call__(self):
        with _lock:
            if self.name not in _pending_periodic:
                _pending_periodic.append(self.name)
        _notify_wakeup()

    def unregister(self):
        with _lock:
            _periodic.pop(self.name, None)


def _notify_wakeup() -> None:
    with _wakeup_lock:
        callbacks = list(_wakeup_callbacks)
    for cb in callbacks:
        try:
            cb()
        except Exception:
            pass


def notify(value: Any) -> None:
    try:
        task_changed.send('jobs', run=value)
    except Exception as exc:
        log.warning(f"notify: {exc}")
    if bus.running:
        bus.publish("task.changed", value)


def record(name: str, value: Any) -> None:
    from .utils.session import status
    status('tasks').set(name, value=value)
    notify(value)


def _run_once(name: str, function: str | None, args: list[Any]):
    from .tasks.helper import execute_one_off
    _busy.set()
    try:
        return execute_one_off(name, function, args)
    finally:
        _busy.clear()


def _run_periodic(name: str):
    from .tasks.helper import execute_task
    _busy.set()
    try:
        return execute_task(name)
    finally:
        _busy.clear()


def register_periodic(name: str, validate: Callable[[datetime], bool], run: Callable[[], Any]) -> PeriodicRegistration:
    if SHUTDOWN_EVENT.is_set():
        raise GracefulExit("Scheduler is stopping")
    with _lock:
        reg = PeriodicRegistration(name=name, validate=validate, run=run)
        _periodic[name] = reg
    _notify_wakeup()
    return reg


def unregister_periodic(name: str) -> None:
    with _lock:
        _periodic.pop(name, None)


def enqueue_initial_due(stop_event=None) -> None:
    now = time.time()
    with _lock:
        items = list(_periodic.items())
    for name, wrapper in items:
        if stop_event is not None and stop_event.is_set():
            break
        if store.reserve_due_task(name, now):
            wrapper()


def submit_once(name: str, function: str | None, args: list[Any] | None = None) -> None:
    if SHUTDOWN_EVENT.is_set():
        raise GracefulExit("Scheduler is stopping")
    if function is not None and not isinstance(function, str):
        raise TypeError('A queued one-off task requires an importable function string')
    with _lock:
        _pending_once.append((name, function, list(args or [])))
    _notify_wakeup()


def is_busy() -> bool:
    return _busy.is_set()


def pending_count() -> int:
    with _lock:
        return len(_pending_once) + len(_pending_periodic)


def pop_next_job():
    with _lock:
        if _pending_once:
            name, function, args = _pending_once.popleft()
            return ("once", name, function, args)
        if _pending_periodic:
            name = _pending_periodic.popleft()
            reg = _periodic.get(name)
            return ("periodic", name, reg)
    return None


def check_due_periodic(now: datetime | None = None, stop_event=None) -> int:
    now = now or datetime.now()
    enqueued = 0
    with _lock:
        items = list(_periodic.items())
    for name, reg in items:
        if stop_event is not None and stop_event.is_set():
            break
        try:
            if reg.validate(now):
                with _lock:
                    if name not in _pending_periodic:
                        _pending_periodic.append(name)
                enqueued += 1
        except Exception as exc:
            log.warning(f"check_due_periodic({name}): {exc}")
    if enqueued:
        _notify_wakeup()
    return enqueued


class AsyncTaskRunner:
    """Asyncio-driven scheduler and single-worker executor replacing Huey's SQLite consumer."""

    def __init__(self, on_tick: Callable[[], None] | None = None,
                 stop_event=None, ready_event=None) -> None:
        self._stop_event = stop_event if stop_event is not None else threading.Event()
        self._ready_event = ready_event
        self._on_tick = on_tick
        self._loop: asyncio.AbstractEventLoop | None = None
        self._worker_wake: asyncio.Event | None = None
        self._sched_wake: asyncio.Event | None = None
        self._async_stop: asyncio.Event | None = None

    def wake(self) -> None:
        loop = self._loop
        if loop is not None and not loop.is_closed():
            try:
                if self._worker_wake is not None:
                    loop.call_soon_threadsafe(self._worker_wake.set)
                if self._sched_wake is not None:
                    loop.call_soon_threadsafe(self._sched_wake.set)
            except RuntimeError:
                pass

    def stop(self) -> None:
        self._stop_event.set()
        loop = self._loop
        if loop is not None and not loop.is_closed():
            try:
                if self._async_stop is not None:
                    loop.call_soon_threadsafe(self._async_stop.set)
                if self._worker_wake is not None:
                    loop.call_soon_threadsafe(self._worker_wake.set)
                if self._sched_wake is not None:
                    loop.call_soon_threadsafe(self._sched_wake.set)
            except RuntimeError:
                pass

    def run(self) -> None:
        from .utils.bus import _make_loop
        loop = _make_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        try:
            loop.run_until_complete(self._serve())
        finally:
            try:
                pending = asyncio.all_tasks(loop)
                for task in pending:
                    task.cancel()
                if pending:
                    loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
                loop.run_until_complete(loop.shutdown_asyncgens())
                # Cancellation of to_thread only cancels its asyncio wrapper.
                # Keep the service alive until the real job threads finish, so
                # the lifecycle can distinguish a clean stop from a forced exit.
                loop.run_until_complete(loop.shutdown_default_executor())
            except Exception:
                pass
            loop.close()
            self._loop = None
            store.reset_connections()

    async def _serve(self) -> None:
        self._worker_wake = asyncio.Event()
        self._sched_wake = asyncio.Event()
        self._async_stop = asyncio.Event()
        if self._stop_event.is_set():
            self._async_stop.set()

        with _wakeup_lock:
            _wakeup_callbacks.append(self.wake)

        worker_task = asyncio.create_task(self._worker_loop(), name="hm-job-worker")
        sched_task = asyncio.create_task(self._schedule_loop(), name="hm-job-scheduler")
        if self._ready_event is not None:
            self._ready_event.set()
        try:
            await self._async_stop.wait()
        finally:
            with _wakeup_lock:
                if self.wake in _wakeup_callbacks:
                    _wakeup_callbacks.remove(self.wake)
            worker_task.cancel()
            sched_task.cancel()
            await asyncio.gather(worker_task, sched_task, return_exceptions=True)

    async def _worker_loop(self) -> None:
        while not self._stop_event.is_set():
            job = pop_next_job()
            if job is None:
                self._worker_wake.clear()
                job = pop_next_job()
                if job is None:
                    await self._worker_wake.wait()
                    continue

            kind = job[0]
            try:
                if kind == "once":
                    _, name, function, args = job
                    await asyncio.to_thread(_run_once, name, function, args)
                elif kind == "periodic":
                    _, name, reg = job
                    if reg is not None:
                        def execute(reg=reg):
                            _busy.set()
                            try:
                                return reg.run()
                            finally:
                                _busy.clear()
                        await asyncio.to_thread(execute)
            except GracefulExit:
                self.stop()
                raise
            except Exception as exc:
                log.exception(f"AsyncTaskRunner worker error on {job[1]}: {exc}")

    async def _schedule_loop(self) -> None:
        while not self._stop_event.is_set():
            if self._on_tick is not None:
                try:
                    self._on_tick()
                except GracefulExit:
                    self.stop()
                    raise

            if check_due_periodic(stop_event=self._stop_event) or pending_count() > 0:
                self._worker_wake.set()

            next_run = store.next_task_run()
            if next_run is None:
                timeout = 60.0
            else:
                delay = max(0.05, next_run - time.time())
                timeout = min(delay, 60.0)

            self._sched_wake.clear()
            try:
                await asyncio.wait_for(self._sched_wake.wait(), timeout=timeout)
            except asyncio.TimeoutError:
                pass
