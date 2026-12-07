from datetime import datetime, timedelta
import threading

from pytimeparse import parse

from .. import jobs
from ..utils.service import run_package, GracefulExit
from ..utils import session, store
from ..utils.log import logger

log = logger(__name__)

CONFIG = {}
CONFIG_LOCK = threading.RLock()


def get_configured_tasks():
    with CONFIG_LOCK:
        return dict(CONFIG)


def has_ran(task_name, outside_timeframe):
    interval = int(outside_timeframe) if isinstance(outside_timeframe, int) else parse(outside_timeframe)
    lr = get_last_run(task_name)
    offset = 10  # trigger 10 seconds earlier; 1s should be sufficient for the task last run to get updated
    return lr and (datetime.now() - lr).total_seconds() + offset <= interval


def within_window(config, now=None):
    now = now or datetime.now()
    current_time = now.time()

    before = config.get("before")
    if before:
        before_limit = datetime.strptime(before, "%H:%M:%S").time()
        if current_time >= before_limit:
            return False

    after = config.get("after")
    if after:
        after_limit = datetime.strptime(after, "%H:%M:%S").time()
        if current_time < after_limit:
            return False

    return True


def _next_at_run(at, now=None):
    now = now or datetime.now()
    target = datetime.combine(now.date(), datetime.strptime(at, "%H:%M:%S").time())
    if target <= now:
        target += timedelta(days=1)
    return target.timestamp()


def schedule_task(task_name, config):
    """Registers a task with Huey and stores its persisted schedule."""
    if not config:
        return None

    config = dict(config)
    function = config.get("function", task_name)
    config["function"] = function

    with CONFIG_LOCK:
        CONFIG[task_name] = config

    interval = config.get("interval")
    at = config.get("at")
    once = bool(config.get("once"))

    if not interval and not at:
        log.warning(f"schedule_task: {task_name} - missing interval/at")
        return None

    interval_seconds = int(parse(interval)) if interval else 86400

    if once and not interval:
        jobs.submit_once(task_name, function if isinstance(function, str) else None,
                         config.get("args", []))
        return None

    next_run = None
    if at and not interval:
        next_run = _next_at_run(at)

    store.ensure_task_schedule(task_name, interval_seconds, next_run)

    def validate(now):
        with CONFIG_LOCK:
            conf = CONFIG.get(task_name)
        if not conf or not within_window(conf, now):
            return False
        return store.reserve_due_task(task_name, now.timestamp())

    def run():
        return execute_task(task_name)

    jobs.register_periodic(task_name, validate, run)

    if once:
        jobs.submit_once(task_name, function if isinstance(function, str) else None,
                         config.get("args", []))
        jobs.unregister_periodic(task_name)

    return task_name


def schedule_from_config(tasks_config):
    tasks = {}
    for task_name, conf in tasks_config.items():
        conf = dict(conf)
        conf['function'] = conf.get('function', f"{task_name}")
        tasks[f"{task_name}"] = conf

    return schedule_tasks(tasks)


def schedule_tasks(configuration):
    """Schedules all tasks dynamically based on defined intervals."""
    results = []
    for task_name in configuration:
        results.append(schedule_task(task_name, configuration[task_name]))
    return results


def execute_task(task_name):
    now = datetime.now()
    with CONFIG_LOCK:
        task_config = CONFIG.get(task_name)
    if not task_config:
        log.warning(f"execute_task: {task_name} - not configured")
        return False

    if not within_window(task_config, now):
        log.debug(f"execute_task: {task_name} - skipped outside time window")
        return False

    interval = parse(task_config.get("interval")) or 86400
    schedule = store.get_task_schedule(task_name) or {}
    next_run = schedule.get("next_run")

    if has_ran(task_name, interval):
        log.debug(f"execute_task: {task_name} - skipping (already ran)")
        return None

    log.info(f"execute_task: {task_name}")
    args = task_config.get("args", [])

    update_run_stats(task_name, now, next_run)
    tag_checks = parse_tag_actions(task_config.get("tags", []))

    r = (tag_checks is not False
         and run_package({
                'function': task_config["function"],
                'args': args
            }, log))

    update_run_stats(task_name, now, next_run, task_result=r)

    duration = (datetime.now() - now).total_seconds()
    log.debug(f"execute_task: {task_name} - result: {r}. Duration: {duration}s.")

    if task_config.get("once"):
        log.info(f"execute_task: {task_name}: removing one-time task.")
        jobs.unregister_periodic(task_name)
        store.remove_task_schedule(task_name)

    return r


def execute_one_off(task_name, function, args):
    now = datetime.now()
    with CONFIG_LOCK:
        config = CONFIG.get(task_name, {})

    if function is None:
        function = config.get("function")

    value = {
        "once": True,
        "function": str(function),
        "interval_seconds": 1,
        "task_start": now.strftime('%Y-%m-%d %H:%M:%S'),
        "task_nextrun": None,
        "task_finish": None,
        "task_result": None,
    }
    jobs.record(task_name, value)

    if not function:
        log.warning(f"execute_one_off: {task_name} - unknown function")
        return False

    r = run_package({'function': function, 'args': args or []}, log)
    value["task_finish"] = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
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
    jobs.unregister_periodic(task_name)
    store.remove_task_schedule(task_name)


def get_last_run(task_name):
    """Retrieve last run time from the state store."""
    last_run = session.status('tasks').get(task_name)
    return last_run and datetime.strptime(last_run['task_start'], "%Y-%m-%d %H:%M:%S")


def update_run_stats(task_name, task_start, next_run=None, task_result=None):
    with CONFIG_LOCK:
        config = CONFIG.get(task_name, {})
    interval = parse(config.get("interval")) if config.get("interval") else 1
    value = {
        "once": config.get("once"),
        "function": str(config.get("function", task_name)),
        "interval_seconds": interval,
        "task_start": task_start.strftime('%Y-%m-%d %H:%M:%S'),
        "task_nextrun": (datetime.fromtimestamp(next_run).strftime('%Y-%m-%d %H:%M:%S')
                         if next_run else None),
        "task_finish": datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        "task_result": task_result,
    }

    jobs.record(task_name, value)
    return value


def get_last_run_status(task_name):
    """Retrieve last run result from the state store."""
    last_run = session.status('tasks').get(task_name)
    return last_run and last_run['task_result']
