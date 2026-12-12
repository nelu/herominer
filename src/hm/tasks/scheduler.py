"""Event-driven asyncio scheduler for automating task execution."""

import time

from .. import jobs, settings
from .helper import CONFIG_LOCK, get_configured_tasks, schedule_tasks, schedule_task
from ..game import tasks, close_game, game_is_open
from ..utils.bus import bus
from ..utils.events import ingest_remote_event, register_event, unregister_event, run_handle_events
from ..utils.service import check_shutdown, GracefulExit
from ..utils import store
from ..utils.log import logger

log = logger(__name__)

_last_idle_check = 0.0
_runner: jobs.AsyncTaskRunner | None = None


def check_idle():
    next_run = store.next_task_run()
    if next_run is None:
        return False

    if 0 < settings.ACTION_DRIVER_IDLE_CLOSE < next_run - time.time():
        is_open = game_is_open()

        if is_open:
            log.info(
                f"check_idle: Entering idle {settings.ACTION_DRIVER_IDLE_CLOSE}s. "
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


def _wake_runner():
    if _runner is not None:
        _runner.wake()


def _stop_runner():
    if _runner is not None:
        _runner.stop()


def stop_scheduler():
    """Stop the running scheduler loop, if any."""
    _stop_runner()


def _on_bus_event(_topic, payload):
    ingest_remote_event(_topic, payload)
    _wake_runner()


def _on_bus_shutdown(_topic, _payload):
    _stop_runner()


def _tick():
    run_handle_events()
    if not keep_running():
        _stop_runner()


def run_scheduled_tasks(stop_event=None, ready_event=None):
    global _runner
    from .daily import run_all_tasks as DailyTasks
    from .hourly import run_all_tasks as HourlyTasks

    if not bus.running:
        raise RuntimeError("The lifecycle must start the bus before the scheduler")
    if stop_event is not None and stop_event.is_set():
        return
    bus.subscribe("event.", _on_bus_event)
    bus.subscribe("control.shutdown", _on_bus_shutdown)
    register_event("schedule_task", handle_schedule_task)
    try:
        tasks.schedule_game_tasks()
        schedule_tasks({
            "hourly": {"function": HourlyTasks, "interval": "1 hour"},
            "daily": {"function": DailyTasks, "interval": "1 day"},
        })
        with CONFIG_LOCK:
            active = list(get_configured_tasks().keys())
        store.prune_task_schedules(active)
        jobs.enqueue_initial_due(stop_event=stop_event)
        _runner = jobs.AsyncTaskRunner(on_tick=_tick, stop_event=stop_event,
                                       ready_event=ready_event)
        log.info("Asyncio multi-task scheduler started...")
        _runner.run()
    except GracefulExit:
        if stop_event is None or not stop_event.is_set():
            raise
    finally:
        bus.unsubscribe("event.", _on_bus_event)
        bus.unsubscribe("control.shutdown", _on_bus_shutdown)
        unregister_event("schedule_task", handle_schedule_task)
        _runner = None
