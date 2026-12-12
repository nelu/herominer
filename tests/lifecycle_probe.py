"""Isolated source/one-file acceptance entry point; never opens a real browser.

Usage: python -m tests.lifecycle_probe MODE ROOT WEB_PORT CTRL_PORT
Compile this same entry point with Nuitka to exercise fault injection under
Windows packaging. Faults stay here, outside the shipped application's API.
"""
import json
import multiprocessing
import os
from pathlib import Path
import sys
import threading
import time


def blocked_worker():
    threading.Event().wait()


def main():
    mode, directory, web_port, ctrl_port = sys.argv[1:]
    root = Path(directory).resolve()
    root.mkdir(parents=True, exist_ok=True)
    os.environ.update({
        'HM_DATA_DIR': str(root / 'data'),
        'HM_PROFILE_DIR': str(root / 'profile'),
        'HM_CONFIG_DIR': str(root / 'config'),
        'HM_INPUT_HTTP_DIR': str(root / 'input'),
        'HM_LOG_FILE': str(root / 'daemon.log'),
        'HM_BUS_HOST': '127.0.0.1',
        'HM_BUS_CTRL_PORT': ctrl_port,
        'HM_BUS_PUB_PORT': '0',
        'HM_BUS_LOG_PORT': '0',
    })

    from hm import daemon, jobs, lifecycle, settings
    from hm.driver import player
    from hm.tasks import scheduler
    from hm.utils import store
    from hm.utils.bus import bus
    from hm.web.websocket_server import SocketIOWebServer

    entered = threading.Event()
    child_pid = None

    def run_job():
        if mode == 'blocked-job':
            entered.set()
            threading.Event().wait()
        else:
            counter = root / 'executions.txt'
            count = int(counter.read_text()) if counter.exists() else 0
            counter.write_text(str(count + 1))
            entered.set()

    def schedule_fixture():
        store.ensure_task_schedule('fixture', 3600, time.time() - 1)
        jobs.register_periodic('fixture',
                               lambda now: store.reserve_due_task('fixture', now.timestamp()),
                               run_job)

    scheduler.tasks.schedule_game_tasks = schedule_fixture
    scheduler.schedule_tasks = lambda _: None
    scheduler.get_configured_tasks = lambda: {'fixture': {}}
    scheduler._tick = lambda: None

    if mode == 'driver-lock':
        child = multiprocessing.Process(target=blocked_worker)
        child.start()
        player.selenium_worker = child
        child_pid = child.pid
        locked = threading.Event()

        def hold_lock():
            with player._lifecycle:
                locked.set()
                threading.Event().wait()

        threading.Thread(target=hold_lock, daemon=True).start()
        if not locked.wait(5):
            raise RuntimeError('Fixture failed to acquire driver lock')

    original = lifecycle.Lifecycle

    class ProbeLifecycle(original):
        def __init__(self, **kwargs):
            server = SocketIOWebServer(host='127.0.0.1', port=int(web_port))
            if mode == 'startup-failure':
                def fail():
                    raise OSError('injected web bind failure')
                server.start = fail
            super().__init__(web_server=server, **kwargs)

        def start(self):
            super().start()
            if self.state == 'running':
                # On restart the already reserved periodic task is not due.
                if mode in ('blocked-job',) or not (root / 'executions.txt').exists():
                    if not entered.wait(5):
                        raise RuntimeError('Fixture job did not start')
                ready = dict(bus.endpoints, web=self.web_server._server.server_port,
                             child=child_pid)
                (root / 'ready.json').write_text(json.dumps(ready))
            return self

    lifecycle.Lifecycle = ProbeLifecycle
    result = daemon.start()
    store.reset_connections()
    return 0 if result else 1


if __name__ == '__main__':
    multiprocessing.freeze_support()
    sys.exit(main())
