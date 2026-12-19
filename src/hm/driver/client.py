"""Parent-side browser worker client and lifecycle."""
import os
import threading
import time
from multiprocessing import Array, Event, Pipe, Process
from uuid import uuid4

import psutil

from ..config.runtime import config_manager
from ..utils.bus import bus
from ..utils.log import logger
from .exceptions import BrowserCommandError
from .processes import browser_processes, owned_process, terminate_processes

log = logger(__package__)


class BrowserClient:
    def __init__(self):
        super().__init__()
        self.selenium_worker = None
        self._requests = threading.RLock()
        self._lifecycle = threading.RLock()
        self._commands = self._stop_event = self._browser_identity = None
        self._worker_revision = -1
        self._worker_browser_binary = None
        self._config_stale = False
        config_manager.subscribe(self._on_config_change)

    def _on_config_change(self, restart=None, **_kwargs):
        if restart == 'worker':
            with self._lifecycle:
                self._config_stale = True

    def _close_worker_channel(self):
        if self._commands is not None:
            self._commands.close()
            self._commands = None

    def _signal_worker_stop(self):
        if self._stop_event is not None:
            self._stop_event.set()

    def _spawn_worker(self):
        from ..utils.service import check_shutdown
        check_shutdown()
        if self.owned_browser():
            raise RuntimeError('The previous browser is still running without its Selenium worker')
        self._close_worker_channel()
        from .worker import run_worker
        ingest_ep = bus.endpoints.get("ingest")
        pub_ep = bus.endpoints.get("pub")
        config = config_manager.snapshot()
        child, self._commands = Pipe()
        self._stop_event = Event()
        self._browser_identity = Array('d', 4)
        self.selenium_worker = Process(
            target=run_worker,
            args=(child, self._stop_event, self._browser_identity, ingest_ep,
                  config['values'], config['revision'], pub_ep),
        )
        try:
            self.selenium_worker.start()
            self._worker_revision = config['revision']
            self._worker_browser_binary = config['values']['browser.binary']
        except Exception:
            self.selenium_worker = None
            self._close_worker_channel()
            raise
        finally:
            child.close()

    def request(self, command, timeout, *, spawn=True, **args):
        """Execute a named operation on the managed session, one at a time."""
        with self._requests:
            with self._lifecycle:
                if spawn:
                    if self.selenium_worker and not self.selenium_worker.is_alive():
                        self.stop_chromium()
                    if self._config_stale:
                        self.stop_chromium()
                        self._config_stale = False
                    if self.selenium_worker is None:
                        self._spawn_worker()
                elif (self._config_stale or self.selenium_worker is None
                      or not self.selenium_worker.is_alive() or not self.owned_browser()):
                    return None
                worker, stopped = self.selenium_worker, self._stop_event
                channel = self._commands
                assert worker and stopped and channel
            request_id = uuid4().hex
            deadline = time.monotonic() + timeout
            try:
                self._sync_worker_config(channel)
                channel.send({'id': request_id, 'command': command, 'args': args})
                while not stopped.is_set():
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError(f'{command}: Selenium worker timed out')
                    if channel.poll(min(.2, remaining)):
                        reply = channel.recv()
                        if isinstance(reply, dict) and reply.get('type'):
                            self._handle_worker_control(reply, channel)
                            continue
                        if reply['id'] != request_id:
                            raise ConnectionError('Mismatched Selenium response')
                        if not reply['ok']:
                            if reply.get('retries_exhausted'):
                                self._recover_exhausted_worker(worker)
                            raise BrowserCommandError(f"{command}: {reply['error']}")
                        return reply['value']
                    if not worker.is_alive():
                        break
                raise ConnectionError(f'{command}: Selenium worker stopped')
            except (OSError, EOFError):
                # This includes TimeoutError. Close the channel before another
                # request can see the timed-out command's late reply.
                self.stop_chromium()
                raise
            finally:
                with self._lifecycle:
                    if self.selenium_worker is None:
                        self._close_worker_channel()

    def page_details(self, expected, timeout=3):
        """Sample the existing session only when no other request is in flight."""
        if not self._requests.acquire(blocking=False):
            return None
        try:
            if expected != self.owned_browser():
                return None
            return self.request('page_details', timeout=timeout, spawn=False)
        except TimeoutError:
            log.warning('Dashboard browser probe timed out after %ss; stopped the managed session', timeout)
        except (OSError, EOFError, RuntimeError, psutil.Error):
            log.debug('Dashboard browser probe failed', exc_info=True)
        finally:
            self._requests.release()

    def _recover_exhausted_worker(self, worker):
        # request() holds _requests so nothing can spawn until cleanup is done.
        with self._lifecycle:
            if self.selenium_worker is not worker:
                return
            processes = set()
            # A failed WebDriver constructor may never register its child PIDs.
            try:
                root = psutil.Process(worker.pid)
                if root.ppid() == os.getpid():
                    processes.update(root.children(recursive=True))
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
            try:
                self.stop_chromium()
            except (RuntimeError, psutil.Error, OSError):
                log.exception('Failed to stop the exhausted Selenium worker')
            try:
                processes.update(browser_processes(self._worker_browser_binary))
                terminate_processes(processes)
            except (psutil.Error, OSError):
                log.exception('Failed to reap browser processes after retry exhaustion')

    def _sync_worker_config(self, channel):
        revision = config_manager.revision
        if revision <= self._worker_revision:
            return
        payload = {
            'revision': revision,
            'source': 'parent',
            'changes': [],
            'hot': config_manager.hot_changes(),
        }
        try:
            channel.send({'type': 'config_update', 'payload': payload})
        except (OSError, EOFError):
            pass

    def _handle_worker_control(self, message, channel):
        kind = message.get('type')
        revision = message.get('revision')
        if kind == 'config_ready':
            if isinstance(revision, int) and revision > self._worker_revision:
                self._worker_revision = revision
            self._sync_worker_config(channel)
        elif kind == 'config_applied':
            if isinstance(revision, int) and revision > self._worker_revision:
                self._worker_revision = revision

    def owned_browser(self):
        return owned_process(self._browser_identity, 0)

    def stop_chromium(self, expected=None):
        with self._lifecycle:
            worker = self.selenium_worker
            proc = self.owned_browser()
            if expected is not None and expected != proc:
                raise RuntimeError('Browser session changed; try again')
            if worker and worker.is_alive():
                self._signal_worker_stop()
                worker.join(timeout=5)
                if worker.is_alive():
                    worker.terminate()
                    worker.join(timeout=5)
                    if worker.is_alive():
                        raise RuntimeError('Selenium worker did not stop')
            for remaining in (self.owned_browser(), owned_process(self._browser_identity, 2)):
                if not remaining or not remaining.is_running():
                    continue
                try:
                    remaining.terminate()
                    remaining.wait(timeout=5)
                except psutil.NoSuchProcess:
                    pass
            self.selenium_worker = None
        # A concurrent request cleans up on its way out. Don't wait for an
        # unrelated new request which might already own the socket.
        if self._requests.acquire(blocking=False):
            try:
                with self._lifecycle:
                    if self.selenium_worker is None:
                        self._close_worker_channel()
            finally:
                self._requests.release()
