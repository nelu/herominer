"""Packaged configuration acceptance probe; never opens a browser.

Compile this entry point with Nuitka one-file and run it with a writable root
argument. It verifies:

* ``.env`` is read from the application root, not the current directory;
* environment and CLI values follow the documented precedence;
* a spawned worker receives the snapshot and applies a later bus update;
* one log record reaches the file once and the bus once.

Exit code 0 means every check passed.
"""
import multiprocessing
import os
from pathlib import Path
import sys
import time


def _child(ready, values, revision, pub_ep, result):
    """Spawned worker: apply the snapshot, report it, then apply one bus update."""
    import json

    import zmq

    from hm.config.opts import CONF, apply_snapshot
    from hm.config.runtime import config_manager

    apply_snapshot(values)
    config_manager.prime(revision)
    result.send({
        'phase': 'snapshot',
        'game_url': CONF.game.url,
        'data_dir': CONF.paths.data_dir,
        'profile_dir': CONF.paths.profile_dir,
        'revision': config_manager.revision,
    })

    if not pub_ep:
        return
    ctx = zmq.Context(io_threads=1)
    sub = ctx.socket(zmq.SUB)
    sub.setsockopt(zmq.LINGER, 0)
    sub.connect(pub_ep)
    sub.setsockopt_string(zmq.SUBSCRIBE, 'config.changed')
    ready.set()
    try:
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if not sub.poll(100):
                continue
            frames = sub.recv_multipart()
            payload = json.loads(frames[1].decode('utf-8'))
            if config_manager.apply_event(payload):
                result.send({
                    'phase': 'update',
                    'game_url': CONF.game.url,
                    'revision': config_manager.revision,
                })
                return
    finally:
        sub.close(linger=0)
        ctx.term()


def _write_env(app_dir, cwd):
    app_dir.mkdir(parents=True, exist_ok=True)
    cwd.mkdir(parents=True, exist_ok=True)
    (app_dir / '.env').write_text(
        'HM_GAME_URL=https://dotenv.example/\n'
        'HM_HEADLESS=1\n',
        encoding='utf-8',
    )
    (cwd / '.env').write_text('HM_GAME_URL=https://wrong-cwd.example/\n', encoding='utf-8')


def main():
    from hm.config import paths
    from hm.config.opts import CONF, load_config, snapshot
    from hm.config.runtime import config_manager
    from hm.utils import log as log_mod
    from hm.utils.bus import bus

    root = Path(sys.argv[1]).resolve()
    app_dir = paths.get_app_dir()
    cwd = root / 'cwd'
    for name in [name for name in os.environ if name.startswith('HM_')]:
        del os.environ[name]
    _write_env(app_dir, cwd)
    os.environ['HM_SHARE_DIR'] = str(root / 'env-share')
    os.chdir(cwd)

    load_config({
        'data_dir': str(root / 'cli-data'),
        'verbosity': 2,
        'log_file': str(root / 'probe.log'),
    })
    config_manager.start()

    assert CONF.game.url == 'https://dotenv.example/', CONF.game.url
    assert CONF.browser.headless is True
    assert CONF.paths.share_dir == str(root / 'env-share'), CONF.paths.share_dir
    assert CONF.paths.data_dir == str(root / 'cli-data'), CONF.paths.data_dir
    assert Path(CONF.paths.profile_dir) == root / 'cli-data' / 'profile', CONF.paths.profile_dir
    assert CONF.logging.verbosity == 2, CONF.logging.verbosity

    bus.start(bind_tcp=True, write_endpoint_file=False)
    pub_ep = bus.endpoints['pub']
    ctx = multiprocessing.get_context('spawn')
    ready = ctx.Event()
    reader, writer = ctx.Pipe(duplex=False)
    child = ctx.Process(
        target=_child,
        args=(ready, snapshot(), config_manager.revision, pub_ep, writer),
    )
    child.start()
    writer.close()
    try:
        if pub_ep:
            assert ready.wait(20), 'child did not connect to the bus'
            time.sleep(.3)
        config_manager.update('game', 'url', 'https://runtime.example/')
        assert reader.poll(20), 'child did not report'
        first = reader.recv()
        assert first['phase'] == 'snapshot', first
        assert first['game_url'] == 'https://dotenv.example/', first
        assert first['data_dir'] == str(root / 'cli-data'), first
        assert Path(first['profile_dir']) == root / 'cli-data' / 'profile', first
        if pub_ep:
            assert reader.poll(20), 'child did not receive the runtime update'
            second = reader.recv()
            assert second['phase'] == 'update', second
            assert second['game_url'] == 'https://runtime.example/', second
            assert second['revision'] > first['revision'], second
    finally:
        child.join(10)
        if child.is_alive():
            child.terminate()

    received = []

    def on_log(_topic, payload):
        if isinstance(payload, dict) and 'packaged-log-once' in payload.get('message', ''):
            received.append(payload)

    bus.subscribe('log.', on_log)
    log_mod.configure_logging()
    marker = 'packaged-log-once'
    log_mod.logger('hm.probe').info(marker)
    deadline = time.monotonic() + 5
    while not received and time.monotonic() < deadline:
        time.sleep(.05)
    for handler in log_mod.logger('hm.probe').handlers:
        handler.flush()
    bus.unsubscribe('log.', on_log)
    file_text = (root / 'probe.log').read_text(encoding='utf-8')
    assert len(received) == 1, f'bus deliveries: {len(received)}'
    assert file_text.count(marker) == 1, f'file deliveries: {file_text.count(marker)}'

    print('CONFIG PROBE OK', flush=True)
    return 0


if __name__ == '__main__':
    multiprocessing.freeze_support()
    sys.exit(main())
