"""Dashboard commands operate on the same driver instance as scheduled tasks."""
import os
import threading

import psutil

from . import player
from .. import settings


def open_game_url(_queue, _stop, timeout):
    browser = player.browser()
    browser.set_page_load_timeout(timeout)
    browser.get(settings.APP_GAME_URL)
    return True


def detected(executable):
    """An executable match proves presence, not ownership."""
    path = os.path.normcase(os.path.abspath(executable))
    denied = False
    for proc in psutil.process_iter(['name']):
        if os.path.normcase(proc.info['name'] or '') != os.path.basename(path):
            continue
        try:
            if os.path.normcase(proc.exe()) == path:
                return 'unmanaged'
        except psutil.NoSuchProcess:
            continue
        except psutil.AccessDenied:
            denied = True
    return 'unknown' if denied else 'stopped'


class DriverControl:
    targets = ('chromium', 'macro-recorder')

    def __init__(self):
        self.lock = threading.RLock()
        self.pending = {}
        self.errors = {}

    def state(self, name):
        if name == 'chromium':
            if player.owned_browser():
                return 'running'
            return detected(settings.SELENIUM_DRIVER['binary_location'])
        if player.owned_recorders():
            return 'running'
        return detected(settings.ACTION_DRIVER_LOCATION)

    def snapshot(self):
        with self.lock:
            result = {}
            for name in self.targets:
                try:
                    state = self.pending.get(name) or self.state(name)
                except (psutil.Error, OSError):
                    state = 'unknown'
                result[name] = dict(state=state, error=self.errors.get(name))
            return result

    def reserve(self, name, action):
        with self.lock:
            if name not in self.targets or action not in ('start', 'kill'):
                raise ValueError('Unknown driver command')
            if name in self.pending or self.state(name) != ('stopped' if action == 'start' else 'running'):
                raise ValueError('Command unavailable for the current driver state')
            expected = None
            if action == 'kill':
                expected = player.owned_browser() if name == 'chromium' else player.owned_recorders()
                if not expected:
                    raise ValueError('The managed process has already exited')
            self.pending[name] = 'starting' if action == 'start' else 'stopping'
            self.errors.pop(name, None)
            return expected

    def execute(self, name, action, expected):
        try:
            if name == 'macro-recorder':
                if action == 'start':
                    player.start_recorder()
                else:
                    player.kill_recorder(expected)
            elif action == 'start':
                if not player.do_request(open_game_url, 30):
                    raise RuntimeError('Chromium could not open the game')
            else:
                from .. import game
                player.stop_chromium(expected=expected)
                game.invalidate_session()
            if action == 'start' and self.state(name) == 'stopped':
                raise RuntimeError('Process exited during startup')
        except Exception as exc:
            with self.lock:
                self.errors[name] = str(exc)
        finally:
            with self.lock:
                self.pending.pop(name, None)
