"""Live Chromium control probe used by the opt-in integration test.

This module is deliberately not named ``test_*`` so unittest discovery never
loads it. Each mode assumes the caller has configured the isolated browser
environment and then imports ``hm`` lazily.
"""
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import psutil


def integration_root():
    override = os.environ.get('HM_BROWSER_INTEGRATION_ROOT')
    if override:
        return Path(override).resolve()
    return Path(__file__).resolve().parents[1] / 'data' / 'integration' / 'browser-control'


def acquire_lock(root):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    path = root / '.lock'
    handle = open(path, 'a+b')
    try:
        if os.fstat(handle.fileno()).st_size == 0:
            handle.write(b'lock')
            handle.flush()
        handle.seek(0)
        if os.name == 'nt':
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        handle.close()
        raise RuntimeError(
            f'Integration browser environment is already in use: {path}'
        ) from exc
    return handle


def release_lock(handle):
    if handle is None:
        return
    try:
        handle.seek(0)
        if os.name == 'nt':
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    finally:
        handle.close()


def _install_fingerprint(source):
    source = Path(source).resolve()
    stat = source.stat()
    versions = []
    try:
        versions = sorted(path.name for path in source.parent.iterdir() if path.is_dir())
    except OSError:
        pass
    return {
        'source': str(source),
        'size': stat.st_size,
        'mtime_ns': stat.st_mtime_ns,
        'versions': versions,
    }


def prepare_environment(root, source):
    """Create the persistent integration tree without touching profiles."""
    root = Path(root).resolve()
    source = Path(source).resolve()
    if source.is_relative_to(root):
        raise ValueError('The integration source must be outside the integration root')
    if not source.is_file():
        raise FileNotFoundError(f'Brave binary not found: {source}')

    root.mkdir(parents=True, exist_ok=True)
    for name in ('profile', 'profile-unmanaged', 'drivers', 'data', 'state', 'input-http'):
        (root / name).mkdir(exist_ok=True)

    install = root / 'Application'
    target = install / source.name
    marker = root / 'install.json'
    fingerprint = _install_fingerprint(source)
    try:
        current = json.loads(marker.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        current = None

    if current != fingerprint or not target.is_file():
        terminate_root_processes(root)
        if install.exists():
            shutil.rmtree(install)
        shutil.copytree(source.parent, install)
        marker.write_text(json.dumps(fingerprint, indent=2), encoding='utf-8')
    return target


def root_processes(root):
    root = Path(root).resolve()
    for proc in psutil.process_iter(['exe']):
        try:
            executable = proc.info.get('exe')
            if executable and Path(executable).resolve().is_relative_to(root):
                yield proc
        except (psutil.Error, OSError, ValueError):
            continue


def terminate_root_processes(root, timeout=10):
    processes = list(root_processes(root))
    for proc in processes:
        try:
            proc.terminate()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
    if processes:
        _, alive = psutil.wait_procs(processes, timeout=timeout)
        for proc in alive:
            try:
                proc.kill()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
        if alive:
            psutil.wait_procs(alive, timeout=5)
    return processes


def _wait_status(client, driver, expected, timeout=120):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for packet in client.get_received():
            if packet.get('name') != 'driver_status':
                continue
            payload = (packet.get('args') or [{}])[0]
            state = payload.get(driver) or {}
            if state.get('error'):
                raise RuntimeError(f'{driver}: {state["error"]}')
            if state.get('state') == expected:
                return
        time.sleep(0.05)
    raise TimeoutError(f'{driver} did not reach {expected!r}')


def _command(client, action, driver='chromium'):
    return client.emit(
        'driver_command',
        {'driver': driver, 'action': action},
        callback=True,
    ) or {}


def _page(_queue, _stop, _timeout):
    from hm.driver import player
    browser = player.browser()
    return {
        'pid': browser.browser_pid,
        'url': browser.current_url,
        'ready': browser.execute_script('return document.readyState'),
    }


def managed():
    from hm import settings
    from hm.driver import player
    from hm.web.websocket_server import SocketIOWebServer

    server = SocketIOWebServer()
    clients = []
    try:
        clients = [server.socketio.test_client(server.app) for _ in range(2)]
        for client in clients:
            client.emit('dashboard_subscribe')

        _wait_status(clients[0], 'chromium', 'stopped')
        _wait_status(clients[1], 'chromium', 'stopped')

        assert _command(clients[0], 'start').get('ok'), 'Start was not accepted'
        assert not _command(clients[1], 'start').get('ok'), 'Duplicate Start was accepted'

        _wait_status(clients[0], 'chromium', 'running', timeout=180)
        _wait_status(clients[1], 'chromium', 'running', timeout=180)

        process = player.owned_browser()
        assert process is not None, 'No managed browser process was found'
        binary = Path(settings.SELENIUM_DRIVER['binary_location']).resolve()
        assert os.path.normcase(str(Path(process.exe()).resolve())) == os.path.normcase(str(binary)), (
            f'Unexpected browser executable: {process.exe()}'
        )
        profile = Path(settings.SELENIUM_DRIVER['user_data_dir']).resolve()
        assert any(str(profile) in arg for arg in process.cmdline()), (
            f'Browser did not use the integration profile: {process.cmdline()}'
        )

        response = player.do_request(_page, 30)
        assert response and 'data' in response, f'Page probe failed: {response}'
        page = response['data']
        assert page['pid'] == process.pid, 'Page PID does not match the owned browser'
        assert page['url'].startswith(('http://', 'https://')), page['url']
        assert page['ready'] == 'complete', page

        assert _command(clients[1], 'kill').get('ok'), 'Kill was not accepted'
        _wait_status(clients[0], 'chromium', 'stopped', timeout=30)
        _wait_status(clients[1], 'chromium', 'stopped', timeout=30)

        try:
            still_running = process.is_running()
        except psutil.NoSuchProcess:
            still_running = False
        assert not still_running, 'Managed browser survived Kill'
        assert player.selenium_worker is None, 'Selenium worker survived Kill'
        assert not _command(clients[0], 'kill').get('ok'), 'Duplicate Kill was accepted'
        print('managed browser start/kill passed', flush=True)
    finally:
        for client in clients:
            try:
                client.disconnect()
            except Exception:
                pass
        try:
            server.stop()
        except Exception:
            pass
        try:
            player.stop_chromium()
        except Exception:
            pass


def unmanaged():
    from hm import settings
    from hm.web.websocket_server import SocketIOWebServer

    root = integration_root()
    binary = Path(settings.SELENIUM_DRIVER['binary_location'])
    profile = Path(settings.SELENIUM_DRIVER['user_data_dir'])
    profile.mkdir(parents=True, exist_ok=True)
    subprocess.Popen(
        [
            str(binary),
            f'--user-data-dir={profile}',
            '--headless=new',
            '--no-first-run',
            '--no-default-browser-check',
            '--disable-sync',
            '--disable-gpu',
            '--remote-debugging-port=0',
            'about:blank',
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    server = SocketIOWebServer()
    client = None
    try:
        client = server.socketio.test_client(server.app)
        client.emit('dashboard_subscribe')
        _wait_status(client, 'chromium', 'unmanaged', timeout=60)

        pids = {proc.pid for proc in root_processes(root)}
        assert pids, 'No isolated browser processes were detected'
        assert not _command(client, 'start').get('ok'), 'Start was accepted for an unmanaged browser'
        assert not _command(client, 'kill').get('ok'), 'Kill was accepted for an unmanaged browser'
        remaining = {proc.pid for proc in root_processes(root)}
        assert pids <= remaining, f'Unmanaged processes were terminated: {pids - remaining}'

        terminate_root_processes(root)
        _wait_status(client, 'chromium', 'stopped', timeout=30)
        assert not list(root_processes(root)), 'Isolated browser processes survived cleanup'
        print('unmanaged browser detection passed', flush=True)
    finally:
        terminate_root_processes(root)
        if client is not None:
            try:
                client.disconnect()
            except Exception:
                pass
        try:
            server.stop()
        except Exception:
            pass


if __name__ == '__main__':
    modes = {'managed': managed, 'unmanaged': unmanaged}
    if len(sys.argv) != 2 or sys.argv[1] not in modes:
        print(f'usage: {Path(__file__).name} [{"|".join(modes)}]', file=sys.stderr)
        raise SystemExit(2)
    modes[sys.argv[1]]()
