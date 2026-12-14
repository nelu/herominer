"""Packaged task-runner acceptance probe; never opens a browser.

Run ``python -m tests.tasks_probe ROOT`` in the source tree, or compile this
entry point with Nuitka one-file and run it with a writable root. It verifies
the step-3 adoption gate:

* two due jobs run serially, once each, on the single worker;
* the periodic reservation survives a stop/start without a second execution;
* removing a shop job through ``/configuration`` removes it from ``/tasks/``,
  the detail route returns 404, and the stale queued callback cannot execute;
* two Socket.IO task clients receive snapshots on subscribe, on removal and on
  reconnect;
* task writes are rejected and the scheduler resolves its timezone after
  packaging.

Exit code 0 means every check passed.
"""
import functools
import json
import multiprocessing
import os
from pathlib import Path
import sys
import threading
import time


SERIAL_SECONDS = 0.25
SHOP_JOB = 'lobby_shop.buy_items-town'
FIXTURE_COUNT = 4


def _append(path, line):
    with open(path, 'a', encoding='utf-8') as file:
        file.write(f'{line}\n')


def main():
    root = Path(sys.argv[1]).resolve()
    root.mkdir(parents=True, exist_ok=True)
    os.environ.update({
        'HM_DATA_DIR': str(root / 'data'),
        'HM_PROFILE_DIR': str(root / 'profile'),
        'HM_CONFIG_DIR': str(root / 'config'),
        'HM_INPUT_HTTP_DIR': str(root / 'input'),
        'HM_LOG_FILE': str(root / 'probe.log'),
        'HM_BUS_HOST': '127.0.0.1',
        'HM_BUS_CTRL_PORT': '0',
        'HM_BUS_PUB_PORT': '0',
        'HM_BUS_LOG_PORT': '0',
    })

    from hm import jobs
    from hm.config.opts import CONF, load_config
    from hm.tasks import scheduler
    from hm.tasks.catalog import TaskSpec, shop_specs
    from hm.utils import store
    from hm.utils.bus import bus
    from hm.web.websocket_server import SocketIOWebServer

    load_config({})
    config_dir = Path(CONF.paths.config_dir)
    config_dir.mkdir(parents=True, exist_ok=True)
    (config_dir / 'shop.json').write_text(json.dumps({
        'lobby_shop': {
            'town': {'interval': '1 hour'},
            'shop2': {'interval': '1 hour'},
        },
    }), encoding='utf-8')

    events = root / 'events.txt'

    def serial_job(name):
        _append(events, f'{name}:start')
        time.sleep(SERIAL_SECONDS)
        _append(events, f'{name}:end')

    def fixture_specs():
        specs = []
        for name in ('probe-a', 'probe-b'):
            store.ensure_task_schedule(name, 3600, time.time() - 1)
            specs.append(TaskSpec(name=name, function=functools.partial(serial_job, name),
                                  interval_seconds=3600))
        shop_file = config_dir / 'shop.json'
        if shop_file.exists():
            specs.extend(shop_specs(json.loads(shop_file.read_text(encoding='utf-8'))))
        return specs

    def wait_for(predicate, timeout=20, message='condition'):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            value = predicate()
            if value:
                return value
            time.sleep(.02)
        raise AssertionError(f'timed out waiting for {message}')

    scheduler.component_specs = fixture_specs
    bus.start(bind_tcp=True, write_endpoint_file=False)
    server = SocketIOWebServer()
    http = server.app.test_client()
    clients = []
    stop = thread = None

    def subscribe():
        client = server.socketio.test_client(server.app)
        clients.append(client)
        client.emit('tasks_subscribe')
        return client

    def wait_snapshot(client, predicate, timeout=15):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            for packet in client.get_received():
                if packet['name'] == 'tasks_snapshot' and predicate(packet['args'][0]):
                    return packet['args'][0]
            time.sleep(.02)
        raise AssertionError('no matching tasks_snapshot received')

    def start_scheduler():
        stop_event = threading.Event()
        ready = threading.Event()
        worker = threading.Thread(target=scheduler.run_scheduled_tasks,
                                  args=(stop_event, ready), name='probe-scheduler', daemon=True)
        worker.start()
        assert ready.wait(20), 'scheduler did not become ready'
        runner = jobs.get_runner()
        assert runner is not None, 'runner was not installed'
        return stop_event, worker, runner

    try:
        stop, thread, runner = start_scheduler()
        assert runner._scheduler.timezone is not None, 'scheduler timezone missing'

        wait_for(lambda: len(http.get('/tasks/', headers={'Accept': 'application/json'})
                             .get_json()) == FIXTURE_COUNT, message='fixture catalog')
        wait_for(lambda: events.exists() and events.read_text(encoding='utf-8').count(':end') == 2,
                 message='serial jobs')
        lines = events.read_text(encoding='utf-8').splitlines()
        assert len(lines) == 4, lines
        assert lines[1].endswith(':end') and lines[2].endswith(':start'), lines
        assert {line.split(':')[0] for line in lines} == {'probe-a', 'probe-b'}, lines

        first, second = subscribe(), subscribe()
        for client in (first, second):
            wait_snapshot(client, lambda snap: SHOP_JOB in snap)

        generation = runner._generations[SHOP_JOB]
        job_id = runner._scheduled[SHOP_JOB]
        response = http.put('/configuration/shop.json',
                            json={'lobby_shop': {'shop2': {'interval': '1 hour'}}})
        assert response.status_code == 200, response.get_json()
        for client in (first, second):
            wait_snapshot(client, lambda snap: SHOP_JOB not in snap)

        assert http.get(f'/tasks/{SHOP_JOB}').status_code == 404
        executed = []
        runner._execute = lambda spec: executed.append(spec.name)
        runner._dispatch(SHOP_JOB, generation, job_id)
        assert executed == [], 'stale callback executed'

        reconnected = subscribe()
        wait_snapshot(reconnected, lambda snap: SHOP_JOB not in snap)

        for method, url in (('post', '/tasks/'), ('put', '/tasks/probe-a'),
                            ('delete', '/tasks/probe-a')):
            assert getattr(http, method)(url, json={}).status_code == 405, method

        stop.set()
        thread.join(20)
        assert not thread.is_alive(), 'scheduler did not stop'
        store.reset_connections()

        stop, thread, runner = start_scheduler()
        assert SHOP_JOB not in runner._specs, 'removed job returned after restart'
        assert http.get(f'/tasks/{SHOP_JOB}').status_code == 404
        text = events.read_text(encoding='utf-8')
        assert text.count('probe-a:start') == 1, text
        assert text.count('probe-b:start') == 1, text
        restarted = subscribe()
        wait_snapshot(restarted, lambda snap: SHOP_JOB not in snap)
    finally:
        if stop is not None:
            stop.set()
        if thread is not None:
            thread.join(20)
        for client in clients:
            if client.is_connected():
                client.disconnect()
        server.stop()
        bus.stop()
        store.reset_connections()

    print('TASKS PROBE OK', flush=True)
    return 0


if __name__ == '__main__':
    multiprocessing.freeze_support()
    sys.exit(main())
