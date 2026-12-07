"""Durable Huey queue and Blinker task notifications."""
from datetime import datetime
import hashlib
import threading
import time

from blinker import signal
from huey import SqliteHuey
from huey.consumer import Consumer

from . import settings
from .utils import store
from .utils.log import logger

log = logger(__name__)

task_changed = signal('task-changed')

_huey = None
_lock = threading.RLock()
_periodic = {}
_busy = threading.Event()


class DaemonConsumer(Consumer):
    def _set_signal_handlers(self):
        pass


def get_huey():
    global _huey
    with _lock:
        if _huey is None:
            settings.PROFILE_DIR.mkdir(parents=True, exist_ok=True)
            huey = SqliteHuey('herominer', filename=str(settings.JOBS_DB_PATH),
                              utc=False, results=False)
            huey.run_once = huey.task(name='run_once')(_run_once)
            _huey = huey
        return _huey


def notify(value):
    try:
        task_changed.send('jobs', run=value)
    except Exception as exc:
        log.warning(f"notify: {exc}")


def record(name, value):
    from .utils.session import status
    status('tasks').set(name, value=value)
    notify(value)


def _run_once(name, function, args):
    from .tasks.helper import execute_one_off
    _busy.set()
    try:
        return execute_one_off(name, function, args)
    finally:
        _busy.clear()


def _run_periodic(name):
    from .tasks.helper import execute_task
    _busy.set()
    try:
        return execute_task(name)
    finally:
        _busy.clear()


def register_periodic(name, validate, run):
    huey = get_huey()
    digest = hashlib.sha1(name.encode('utf-8')).hexdigest()[:12]
    run.__name__ = f"periodic_{digest}"
    run.__module__ = __name__
    with _lock:
        old = _periodic.pop(name, None)
        if old is not None:
            old.unregister()
        wrapper = huey.periodic_task(validate, name=run.__name__)(run)
        _periodic[name] = wrapper
        return wrapper


def unregister_periodic(name):
    with _lock:
        wrapper = _periodic.pop(name, None)
        if wrapper is not None:
            wrapper.unregister()


def enqueue_initial_due():
    now = time.time()
    for name, wrapper in list(_periodic.items()):
        if store.reserve_due_task(name, now):
            wrapper()


def submit_once(name, function, args=None):
    if function is not None and not isinstance(function, str):
        raise TypeError('A queued one-off task requires an importable function string')
    get_huey().run_once(name, function, list(args or []))


def is_busy():
    return _busy.is_set()


def pending_count():
    try:
        return get_huey().pending_count()
    except Exception:
        return 0
