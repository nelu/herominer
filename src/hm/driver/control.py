"""Dashboard commands operate on the same driver instance as scheduled tasks."""
import os
import threading
import time

import psutil

from .runtime import player
from ..config.opts import driver_conf
from ..config.opts import CONF


def find_process(executable, *, chromium=False):
    """Return presence and a representative process, without claiming ownership."""
    if not executable:
        return 'stopped', None
    path = os.path.normcase(os.path.abspath(executable))
    denied = False
    found = False
    fallback = None
    for proc in psutil.process_iter(['name']):
        if os.path.normcase(proc.info['name'] or '') != os.path.basename(path):
            continue
        try:
            if os.path.normcase(proc.exe()) != path or not proc.is_running():
                continue
            found = True
            if not chromium:
                return 'unmanaged', proc
            # Use the browser PID rather than a renderer/GPU/utility PID.
            try:
                args = proc.cmdline()
            except psutil.AccessDenied:
                fallback = fallback or proc
                continue
            if not any(arg == '--type' or arg.startswith('--type=') for arg in args[1:]):
                return 'unmanaged', proc
        except psutil.NoSuchProcess:
            continue
        except psutil.AccessDenied:
            denied = True
    return ('unmanaged', fallback) if found else ('unknown' if denied else 'stopped', None)


def process_details(process, *, recorder=False):
    pid = getattr(process, 'pid', None)
    if type(pid) is not int:
        return {}
    try:
        started = (psutil.Process(pid) if recorder else process).create_time()
        if recorder and process.poll() is not None:
            return {}
    except psutil.NoSuchProcess:
        return {}
    except (psutil.Error, OSError):
        started = None
    return dict(pid=pid, started=started)


class ResourceSampler:
    """Cache RSS and normalized CPU readings for one process identity."""

    def __init__(self, *, include_children=False):
        self.include_children = include_children
        self.identity = None
        self.sampled_at = None
        self.counters = {}
        self.metrics = {}

    def snapshot(self, pid, started):
        identity = (pid, started) if pid is not None and started is not None else None
        if identity != self.identity:
            self.identity = identity
            self.sampled_at = None
            self.counters = {}
            self.metrics = {}
        if identity is None:
            return self.metrics

        now = time.monotonic()
        if self.sampled_at is not None and now - self.sampled_at < 5:
            return self.metrics

        try:
            memory, counters = self._read(*identity)
            metrics: dict[str, int | float] = {'memory': memory}
            logical_cpus = psutil.cpu_count()
            common = counters.keys() & self.counters.keys()
            if self.sampled_at is not None and logical_cpus and common:
                delta = sum(max(0, counters[key] - self.counters[key]) for key in common)
                percent = 100 * delta / ((now - self.sampled_at) * logical_cpus)
                metrics['cpu'] = round(min(100.0, percent), 1)
        except (psutil.Error, OSError):
            metrics, counters = {}, {}

        self.sampled_at, self.counters, self.metrics = now, counters, metrics
        return self.metrics

    def _read(self, pid, started):
        root = psutil.Process(pid)
        if root.create_time() != started:
            raise psutil.NoSuchProcess(pid)
        children = root.children(recursive=True) if self.include_children else []
        memory, counters = 0, {}
        for proc in (root, *children):
            try:
                key = proc.pid, proc.create_time()
                with proc.oneshot():
                    cpu_times = proc.cpu_times()
                    rss = proc.memory_info().rss
                if key not in counters:
                    counters[key] = cpu_times.user + cpu_times.system
                    memory += rss
            except psutil.NoSuchProcess:
                if proc is root:
                    raise
                # Browser children can exit while walking the tree.
        return memory, counters


class DriverControl:
    targets = ('chromium', 'macro-recorder')

    def __init__(self):
        self.lock = threading.RLock()
        self.pending = {}
        self.errors = {}
        self._resources = {name: ResourceSampler(include_children=name == 'chromium') for name in self.targets}
        self._page_process = None
        self._page = {}
        self._probe_running = False
        self._last_probe = float('-inf')

    @staticmethod
    def _find_unmanaged(name):
        if name == 'chromium':
            return find_process(driver_conf()['binary_location'], chromium=True)
        return find_process(CONF.driver.path)

    def state(self, name):
        owned = player.owned_browser() if name == 'chromium' else player.owned_recorders()
        return 'running' if owned else self._find_unmanaged(name)[0]

    def snapshot(self, *, refresh_page=False):
        with self.lock:
            result = {}
            browser = None
            playing = None
            for name in self.targets:
                details = {}
                macro = None
                try:
                    state = self.pending.get(name)
                    if not state:
                        if name == 'chromium':
                            browser = owned = player.owned_browser()
                        else:
                            recorders, playing, macro = player.recorder_status()
                            owned = recorders[0] if recorders else None
                        if owned:
                            state = 'running'
                            recorder = name == 'macro-recorder'
                            details.update(process_details(owned, recorder=recorder))
                            if recorder:
                                details.update(busy=playing, macro=macro)
                        else:
                            state, process = self._find_unmanaged(name)
                            details.update(process_details(process))
                except (psutil.Error, OSError):
                    state = 'unknown'
                resources = self._resources[name].snapshot(details.get('pid'), details.get('started'))
                details.update(resources)
                result[name] = dict(state=state, error=self.errors.get(name), **details)
            if browser != self._page_process:
                self._page_process = browser
                self._page = {}
                self._last_probe = float('-inf')
            if browser:
                result['chromium'].update(self._page)
                if refresh_page and playing is not None:
                    self._schedule_probe(browser, playing)
            return result

    def _schedule_probe(self, browser, playing):
        if self._probe_running or (playing and not CONF.driver.probe_while_playing):
            return
        now = time.monotonic()
        if now - self._last_probe < (30 if playing else 5):
            return
        self._probe_running = True
        self._last_probe = now
        threading.Thread(target=self._refresh_page, args=(browser,), name='dashboard-page-probe', daemon=True).start()

    def _refresh_page(self, browser):
        try:
            _, playing, _ = player.recorder_status()
            if playing and not CONF.driver.probe_while_playing:
                return
            details = player.page_details(browser, timeout=10 if playing else 3)
            if details:
                with self.lock:
                    if browser == self._page_process and browser == player.owned_browser():
                        self._page = details
        except (psutil.Error, OSError):
            pass  # The observed process can exit during the probe.
        finally:
            with self.lock:
                self._probe_running = False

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
                player.request('open_game', timeout=150)
            else:
                from ..game.lifecycle import invalidate_session
                player.stop_chromium(expected=expected)
                invalidate_session()
            if action == 'start' and self.state(name) == 'stopped':
                raise RuntimeError('Process exited during startup')
        except Exception as exc:
            with self.lock:
                self.errors[name] = str(exc)
        finally:
            with self.lock:
                self.pending.pop(name, None)
