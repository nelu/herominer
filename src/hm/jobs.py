"""APScheduler-backed task runner with Blinker/ZeroMQ change notifications.

One :class:`JobRunner` owns a single-worker APScheduler instance and the live
task catalog.  The catalog is reconciled from configuration, so edits made
through ``/configuration`` add, update or remove jobs without a restart.
"""
from __future__ import annotations

import threading
import uuid
from datetime import datetime
from typing import Any, Iterable

from apscheduler.executors.pool import ThreadPoolExecutor
from apscheduler.jobstores.base import JobLookupError
from apscheduler.jobstores.memory import MemoryJobStore
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.date import DateTrigger
from apscheduler.triggers.interval import IntervalTrigger
from blinker import signal

from .tasks.catalog import TaskSpec, next_at_run, next_window_open, within_window
from .timeutil import app_from_timestamp, app_now, app_tz
from .utils import store
from .utils.bus import bus
from .utils.log import logger
from .utils.service import GracefulExit, SHUTDOWN_EVENT

log = logger(__name__)

task_changed = signal('task-changed')

_BUSY_LOCK = threading.Lock()
_BUSY = 0
_runner: 'JobRunner | None' = None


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


def is_busy() -> bool:
    with _BUSY_LOCK:
        return _BUSY > 0


def _enter_busy() -> None:
    global _BUSY
    with _BUSY_LOCK:
        _BUSY += 1


def _leave_busy() -> None:
    global _BUSY
    with _BUSY_LOCK:
        _BUSY = max(0, _BUSY - 1)


class JobRunner:
    """Single-worker scheduler whose job list mirrors the component catalog."""

    def __init__(self, *, on_tick=None, stop_event=None, ready_event=None) -> None:
        self._stop_event = stop_event if stop_event is not None else threading.Event()
        self._ready_event = ready_event
        self._on_tick = on_tick
        self._lock = threading.RLock()
        self._specs: dict[str, TaskSpec] = {}
        self._generations: dict[str, str] = {}
        self._scheduled: dict[str, str] = {}
        self._stopping = False
        self._started = False
        self._executor = ThreadPoolExecutor(max_workers=1)
        self._scheduler = BackgroundScheduler(
            timezone=app_tz(),
            jobstores={'default': MemoryJobStore()},
            executors={'default': self._executor},
            job_defaults={
                'coalesce': True,
                'max_instances': 1,
                'misfire_grace_time': None,
            },
        )

    # -- catalog management -------------------------------------------------
    @staticmethod
    def _timing(spec):
        return spec.interval_seconds, spec.at, spec.before, spec.after, spec.once

    def register(self, spec: TaskSpec) -> None:
        if spec.interval_seconds is None and not spec.at:
            log.warning(f"register: {spec.name} - missing interval/at")
            return
        with self._lock:
            if self._stopping or self._stop_event.is_set():
                return
            old = self._specs.get(spec.name)
            if old is not None and self._timing(old) == self._timing(spec):
                self._specs[spec.name] = spec
                return
            if not spec.once:
                initial = next_at_run(spec.daily_at) if spec.daily_at else None
                store.ensure_task_schedule(spec.name, spec.interval_seconds or 86400, initial)
            elif old is not None and not old.once:
                store.remove_task_schedule(spec.name)
            self._remove_job(spec.name)
            self._generations[spec.name] = uuid.uuid4().hex
            self._specs[spec.name] = spec
            self._schedule(spec)

    def remove(self, name: str) -> None:
        with self._lock:
            store.remove_task_schedule(name)
            self._specs.pop(name, None)
            self._generations.pop(name, None)
            self._remove_job(name)

    def reconcile(self, specs: Iterable[TaskSpec]) -> bool:
        desired = {spec.name: spec for spec in specs}
        with self._lock:
            if self._stopping or self._stop_event.is_set():
                return False
            for name in self._specs.keys() - desired.keys():
                self.remove(name)
            for spec in desired.values():
                self.register(spec)
            return True

    # -- scheduling ---------------------------------------------------------
    def _next_run_time(self, spec: TaskSpec) -> datetime:
        if spec.once:
            return app_now()
        schedule = store.get_task_schedule(spec.name) or {}
        next_run = schedule.get('next_run')
        now = app_now()
        when = app_from_timestamp(next_run) if next_run is not None and next_run > now.timestamp() else now
        return next_window_open(spec, when)

    def _schedule(self, spec: TaskSpec) -> None:
        name = spec.name
        job_id = f'task:{uuid.uuid4().hex}'
        self._scheduler.add_job(
            self._dispatch,
            trigger=DateTrigger(run_date=self._next_run_time(spec), timezone=self._scheduler.timezone),
            id=job_id,
            kwargs={'name': name, 'generation': self._generations[name], 'job_id': job_id},
        )
        self._scheduled[name] = job_id

    def _remove_job(self, name: str) -> None:
        job_id = self._scheduled.pop(name, None)
        if job_id is None:
            return
        try:
            self._scheduler.remove_job(job_id)
        except JobLookupError:
            pass

    # -- execution ----------------------------------------------------------
    def _dispatch(self, name: str, generation: str, job_id: str) -> None:
        with self._lock:
            if (self._stopping or self._stop_event.is_set() or SHUTDOWN_EVENT.is_set()
                    or self._generations.get(name) != generation
                    or self._scheduled.get(name) != job_id):
                return
            spec = self._specs[name]
            self._scheduled.pop(name)
            now = app_now()
            claimed = False
            if within_window(spec, now):
                following = next_at_run(spec.daily_at, now) if spec.daily_at and not spec.once else None
                claimed = spec.once or store.reserve_due_task(name, now.timestamp(), next_run=following)
            if not spec.once:
                self._schedule(spec)
        if not claimed and not spec.once:
            notify({'catalog': True})
            return

        try:
            if claimed:
                self._execute(spec)
        except GracefulExit:
            self.stop()
            return
        finally:
            if spec.once:
                with self._lock:
                    removed = self._generations.get(name) == generation
                    if removed:
                        self.remove(name)
                if removed:
                    notify({'catalog': True})

    def _execute(self, spec: TaskSpec) -> Any:
        from .tasks.helper import execute_spec

        _enter_busy()
        try:
            return execute_spec(spec)
        except GracefulExit:
            raise
        except Exception as exc:
            log.exception(f"JobRunner: {spec.name} failed: {exc}")
        finally:
            _leave_busy()

    def submit_once(self, name: str, function: str | None, args: list[Any] | None = None) -> None:
        if SHUTDOWN_EVENT.is_set():
            raise GracefulExit("Scheduler is stopping")
        if function is not None and not isinstance(function, str):
            raise TypeError('A queued one-off task requires an importable function string')
        self._scheduler.add_job(
            self._run_once,
            trigger=DateTrigger(run_date=app_now(), timezone=self._scheduler.timezone),
            id=f"once::{name}::{uuid.uuid4()}",
            kwargs={'name': name, 'function': function, 'args': list(args or [])},
        )

    def _run_once(self, name: str, function: str | None, args: list[Any]) -> None:
        from .tasks.helper import execute_one_off

        _enter_busy()
        try:
            execute_one_off(name, function, args)
        finally:
            _leave_busy()

    def _maintenance(self) -> None:
        if self._stopping:
            return
        if self._on_tick is not None:
            try:
                self._on_tick()
            except GracefulExit:
                self.stop()

    # -- lifecycle ----------------------------------------------------------
    def run(self) -> None:
        if self._stop_event.is_set():
            return

        set_runner(self)
        with self._lock:
            self._scheduler.start(paused=True)
            self._scheduler.add_job(
                self._maintenance,
                trigger=IntervalTrigger(seconds=30, timezone=self._scheduler.timezone),
                id='_maintenance',
            )
            self._started = True
            self._scheduler.resume()
        notify({'catalog': True})
        if self._ready_event is not None:
            self._ready_event.set()
        log.info("APScheduler task runner started...")
        try:
            self._stop_event.wait()
        finally:
            self.stop()
            # APScheduler holds its job-store lock during shutdown. Join the
            # worker separately so final callbacks can still query the catalog.
            self._scheduler.shutdown(wait=False)
            self._executor.shutdown(wait=True)
            self._started = False
            set_runner(None)
            store.reset_connections()

    def stop(self) -> None:
        self._stopping = True
        self._stop_event.set()

    def next_run(self, name: str) -> datetime | None:
        with self._lock:
            job_id = self._scheduled.get(name)
            job = self._scheduler.get_job(job_id) if job_id is not None else None
            if job is not None:
                return getattr(job, 'next_run_time', None)
            return None

    def catalog_snapshot(self, task_id=None):
        with self._lock:
            return [(spec, self.next_run(name)) for name, spec in self._specs.items()
                    if task_id is None or name == task_id]


def set_runner(runner: JobRunner | None) -> None:
    global _runner
    _runner = runner


def get_runner() -> JobRunner | None:
    return _runner


def register(spec: TaskSpec) -> None:
    if _runner is not None:
        _runner.register(spec)


def remove(name: str) -> None:
    if _runner is not None:
        _runner.remove(name)


def reconcile(specs: Iterable[TaskSpec]) -> None:
    if _runner is not None:
        _runner.reconcile(specs)


def submit_once(name: str, function: str | None, args: list[Any] | None = None) -> None:
    if _runner is None:
        log.warning(f"submit_once: no active runner for {name}")
        return
    _runner.submit_once(name, function, args)
