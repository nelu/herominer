"""Scheduler for automating tasks execution"""

import time

from .. import jobs, settings
from .helper import CONFIG_LOCK, get_configured_tasks, schedule_tasks, schedule_task
from ..game import tasks, close_game, game_is_open
from ..utils.events import run_handle_events, register_event
from ..utils.service import check_shutdown
from ..utils import store
from ..utils.log import logger

log = logger(__name__)

_last_idle_check = 0.0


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


def run_scheduled_tasks():
    from .daily import run_all_tasks as DailyTasks
    from .hourly import run_all_tasks as HourlyTasks

    register_event("schedule_task", handle_schedule_task)

    tasks.schedule_game_tasks()

    schedule_tasks({
        "hourly": {
            "function": HourlyTasks,
            "interval": "1 hour",
        },
        "daily": {
            "function": DailyTasks,
            "interval": "1 day",
        }
    })

    with CONFIG_LOCK:
        active = list(get_configured_tasks().keys())
    store.prune_task_schedules(active)

    jobs.enqueue_initial_due()
    consumer = jobs.DaemonConsumer(jobs.get_huey(), workers=1, worker_type='thread')
    consumer.start()
    log.info("Multi-task scheduler started...")

    try:
        while keep_running():
            run_handle_events()
            time.sleep(1)
    finally:
        consumer.stop()
