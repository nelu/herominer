from datetime import datetime
import threading
import time

from pytimeparse import parse

from .. import jobs
from ..timeutil import app_from_timestamp, app_now
from ..utils.service import run_package, GracefulExit
from ..utils import session, store
from ..utils.log import logger
from .catalog import TaskSpec, spec_from_config, within_window

log = logger(__name__)

CONFIG = {}
CONFIG_LOCK = threading.RLock()


def get_configured_tasks():
    with CONFIG_LOCK:
        return dict(CONFIG)


def has_ran(task_name, outside_timeframe):
    interval = int(outside_timeframe) if isinstance(outside_timeframe, int) else parse(outside_timeframe)
    if interval is None:
        return False
    lr = get_last_run(task_name)
    offset = 10  # trigger 10 seconds earlier; 1s should be sufficient for the task last run to get updated
    return lr and time.time() - lr.timestamp() + offset <= interval


def schedule_task(task_name, config):
    """Add or update one task from a configuration mapping."""
    if not config:
        return None

    config = dict(config)
    config.setdefault("function", task_name)

    with CONFIG_LOCK:
        CONFIG[task_name] = config

    spec = spec_from_config(task_name, config)
    if spec is None:
        log.warning(f"schedule_task: {task_name} - missing interval/at")
        return None

    jobs.register(spec)
    return task_name


def register_spec(spec: TaskSpec) -> None:
    with CONFIG_LOCK:
        CONFIG[spec.name] = _spec_config(spec)
    jobs.register(spec)


def _spec_config(spec: TaskSpec) -> dict:
    return {
        "function": spec.function,
        "args": list(spec.args),
        "interval": spec.interval_seconds,
        "at": spec.at,
        "before": spec.before,
        "after": spec.after,
        "once": spec.once,
        "tags": list(spec.tags),
    }


def set_catalog(specs) -> None:
    """Replace the configured-task view with the current catalog."""
    entries = {spec.name: _spec_config(spec) for spec in specs}
    with CONFIG_LOCK:
        CONFIG.clear()
        CONFIG.update(entries)


def execute_task(task_name):
    with CONFIG_LOCK:
        task_config = CONFIG.get(task_name)
    if not task_config:
        log.warning(f"execute_task: {task_name} - not configured")
        return False

    spec = spec_from_config(task_name, task_config)
    if spec is None:
        log.warning(f"execute_task: {task_name} - missing interval/at")
        return False

    return execute_spec(spec)


def execute_spec(spec: TaskSpec):
    now = app_now()

    if not within_window(spec, now):
        log.debug(f"execute_task: {spec.name} - skipped outside time window")
        return False

    interval_seconds = spec.interval_seconds or 86400
    schedule = store.get_task_schedule(spec.name) or {}
    next_run = schedule.get("next_run")

    if spec.daily_at:
        last_run = get_last_run(spec.name)
        already_ran = last_run is not None and last_run.date() == now.date()
    else:
        already_ran = has_ran(spec.name, interval_seconds)
    if already_ran:
        log.debug(f"execute_task: {spec.name} - skipping (already ran)")
        return None

    log.info(f"execute_task: {spec.name}")

    started = time.monotonic()
    update_run_stats(spec.name, now, next_run, interval_seconds=interval_seconds,
                     once=spec.once, function=spec.function)
    tag_checks = parse_tag_actions(spec.tags)

    r = (tag_checks is not False
         and run_package({
                'function': spec.function,
                'args': list(spec.args)
            }, log))

    update_run_stats(spec.name, now, next_run, task_result=r,
                     interval_seconds=interval_seconds, once=spec.once,
                     function=spec.function)

    duration = time.monotonic() - started
    log.debug(f"execute_task: {spec.name} - result: {r}. Duration: {duration}s.")

    return r


def execute_one_off(task_name, function, args):
    now = app_now()
    with CONFIG_LOCK:
        config = CONFIG.get(task_name, {})

    if function is None:
        function = config.get("function")

    value = {
        "once": True,
        "function": str(function),
        "interval_seconds": 1,
        "task_start": now.strftime('%Y-%m-%d %H:%M:%S'),
        "task_start_epoch": now.timestamp(),
        "task_nextrun": None,
        "task_finish": None,
        "task_result": None,
    }
    jobs.record(task_name, value)

    if not function:
        log.warning(f"execute_one_off: {task_name} - unknown function")
        return False

    r = run_package({'function': function, 'args': args or []}, log)
    value["task_finish"] = app_now().strftime('%Y-%m-%d %H:%M:%S')
    value["task_result"] = r
    jobs.record(task_name, value)
    return r


def parse_tag_actions(tags):
    r = None
    for tag in tags:
        if ':' not in tag:
            continue

        tag_action, method_name = tag.split(':', 1)

        match tag_action:
            case 'if':
                r = bool(run_package({'function': method_name}, log, False))
            case 'do':
                pass
            case _:
                pass

        if r is False:
            break

    return r


def set_task_config(task_name, config):
    """Sets or updates the configuration for a task."""
    with CONFIG_LOCK:
        CONFIG[task_name] = config
    log.debug(
        f"Task created: {task_name} → interval: {config.get('interval')} - at: {config.get('at')} - after: {config.get('after')}")


def remove_task(task_name):
    with CONFIG_LOCK:
        CONFIG.pop(task_name, None)
    jobs.remove(task_name)


def get_last_run(task_name):
    """Retrieve the last run as an aware datetime in the current app zone."""
    last_run = session.status('tasks').get(task_name)
    if not last_run:
        return None
    timestamp = last_run.get('task_start_epoch')
    if timestamp is None:
        # Older records were written in the system timezone.
        timestamp = datetime.strptime(last_run['task_start'], "%Y-%m-%d %H:%M:%S").timestamp()
    return app_from_timestamp(timestamp)


def update_run_stats(task_name, task_start, next_run=None, task_result=None, *,
                     interval_seconds=None, once=None, function=None):
    with CONFIG_LOCK:
        config = CONFIG.get(task_name, {})

    if interval_seconds is None:
        interval = config.get("interval")
        interval_seconds = int(interval) if isinstance(interval, (int, float)) else (parse(interval) if interval else 1)
    if once is None:
        once = config.get("once")
    if function is None:
        function = config.get("function", task_name)

    value = {
        "once": once,
        "function": str(function),
        "interval_seconds": interval_seconds,
        "task_start": task_start.strftime('%Y-%m-%d %H:%M:%S'),
        "task_start_epoch": task_start.timestamp(),
        "task_nextrun": (app_from_timestamp(next_run).strftime('%Y-%m-%d %H:%M:%S')
                         if next_run is not None else None),
        "task_finish": app_now().strftime('%Y-%m-%d %H:%M:%S'),
        "task_result": task_result,
    }

    jobs.record(task_name, value)
    return value


def get_last_run_status(task_name):
    """Retrieve last run result from the state store."""
    last_run = session.status('tasks').get(task_name)
    return last_run and last_run['task_result']
