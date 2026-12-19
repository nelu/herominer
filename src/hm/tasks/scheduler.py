"""Catalog reconciliation, idle handling and lifecycle wiring for the runner."""

import threading
import time

from .. import jobs
from ..config.opts import CONF
from ..config.runtime import JSON_GROUP
from ..config.signals import config_changed
from .catalog import component_specs
from .helper import schedule_task, set_catalog
from ..game.lifecycle import close_game, game_is_open
from ..utils.bus import bus
from ..utils.events import ingest_remote_event, register_event, unregister_event, run_handle_events
from ..utils.service import check_shutdown, GracefulExit
from ..utils import store
from ..utils.log import logger

log = logger(__name__)

_last_idle_check = 0.0
_runner: jobs.JobRunner | None = None
_reload_event = threading.Event()
_reload_stop = threading.Event()


def check_idle():
    next_run = store.next_task_run()
    if next_run is None:
        return False

    if 0 < CONF.driver.idle_close < next_run - time.time():
        is_open = game_is_open()

        if is_open:
            log.info(
                f"check_idle: Entering idle {CONF.driver.idle_close}s. "
                f"is_open: {is_open} Next job: {next_run}")
            close_game()
            return True

    return False


def handle_schedule_task(data):
    try:
        task_name = data.get("name")
        function = data.get("function")
        interval = data.get("interval")
        args = data.get("args", [])
        once = data.get("once", False)

        log.info(f"[schedule_task] Scheduled task '{task_name}' -> {function} (once={once})")

        if not all([task_name, function, interval]):
            log.warning(f"[schedule_task] Missing required fields: {data}")
            return

        config = {
            "function": function,
            "interval": interval,
            "args": args,
            "once": once
        }

        schedule_task(task_name, config)

    except Exception as e:
        log.exception(f"[schedule_task] Failed to schedule task: {e}")


def keep_running():
    global _last_idle_check

    if check_shutdown():
        log.warning("Shutdown received")
        return False

    now = time.monotonic()
    if now - _last_idle_check >= 60:
        _last_idle_check = now
        check_idle()

    return True


def _tick():
    run_handle_events()
    if not keep_running() and _runner is not None:
        _runner.stop()


def _stop_runner():
    if _runner is not None:
        _runner.stop()


def stop_scheduler():
    """Stop the running scheduler loop, if any."""
    _stop_runner()


def _on_bus_event(_topic, payload):
    ingest_remote_event(_topic, payload)


def _on_bus_shutdown(_topic, _payload):
    _stop_runner()


def _on_config_changed(_sender, changes=(), **_kwargs):
    if any(change.get('group') == JSON_GROUP for change in changes or ()):
        _reload_event.set()


def _reload_catalog():
    runner = _runner
    if runner is None or _reload_stop.is_set():
        return
    try:
        specs = component_specs()
        if not runner.reconcile(specs):
            return
        set_catalog(specs)
    except Exception as exc:
        log.exception(f"reload: failed to reconcile task catalog: {exc}")
        return
    jobs.notify({'catalog': True})
    log.info(f"reload: task catalog reconciled ({len(specs)} jobs)")


def _reload_loop():
    while not _reload_stop.is_set():
        if not _reload_event.wait(0.5):
            continue
        _reload_event.clear()
        # Debounce rapid multi-file edits before reading the files again.
        time.sleep(0.1)
        _reload_event.clear()
        if not _reload_stop.is_set():
            _reload_catalog()


def run_scheduled_tasks(stop_event=None, ready_event=None):
    global _runner

    if not bus.running:
        raise RuntimeError("The lifecycle must start the bus before the scheduler")
    if stop_event is not None and stop_event.is_set():
        return
    bus.subscribe("event.", _on_bus_event)
    bus.subscribe("control.shutdown", _on_bus_shutdown)
    register_event("schedule_task", handle_schedule_task)
    config_changed.connect(_on_config_changed, weak=False)
    _reload_event.clear()
    _reload_stop.clear()
    reload_thread = threading.Thread(target=_reload_loop, name="hm-task-reload", daemon=True)
    reload_thread.start()
    try:
        specs = component_specs()
        store.prune_task_schedules([spec.name for spec in specs])
        set_catalog(specs)
        runner = jobs.JobRunner(on_tick=_tick, stop_event=stop_event, ready_event=ready_event)
        _runner = runner
        jobs.set_runner(runner)
        for spec in specs:
            runner.register(spec)
        runner.run()
    except GracefulExit:
        if stop_event is None or not stop_event.is_set():
            raise
    finally:
        _reload_stop.set()
        _reload_event.set()
        reload_thread.join(timeout=1)
        config_changed.disconnect(_on_config_changed)
        bus.unsubscribe("event.", _on_bus_event)
        bus.unsubscribe("control.shutdown", _on_bus_shutdown)
        unregister_event("schedule_task", handle_schedule_task)
        _runner = None
