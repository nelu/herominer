import asyncio
import json
from multiprocessing import Array, Event, Pipe, Process
import re
import os
import threading
import time

import psutil
import win32gui
import win32process
from uuid import uuid4

from ..config import driver_conf
from ..config.opts import CONF
from ..config.runtime import config_manager
from .macrorecorder import MacroRecorderDriver
from .config import JSONConfig
from .chromedriver import resolve_driver_settings
from seleniumwire import SeleniumWireOptions
from seleniumwire.utils import decode
from seleniumwire_gpl import UndetectedChrome
from undetected_chromedriver import ChromeOptions

from ..utils.bus import bus
from ..utils.log import logger

log = logger(__name__)


async def _cancel_pending_proxy_tasks():
    current_task = asyncio.current_task()
    pending_tasks = [
        task for task in asyncio.all_tasks()
        if task is not current_task
    ]
    for task in pending_tasks:
        task.cancel()
    if pending_tasks:
        await asyncio.gather(*pending_tasks, return_exceptions=True)


class ManagedUndetectedChrome(UndetectedChrome):
    def quit(self):
        backend = getattr(self, 'backend', None)
        try:
            super().quit()
        finally:
            if backend and not getattr(self, '_wire_backend_stopped', False):
                try:
                    try:
                        backend._shutdown_mitmproxy()
                    finally:
                        backend.storage.cleanup()
                finally:
                    event_loop = getattr(backend, 'event_loop', None)
                    thread = getattr(backend, 'thread', None)
                    if event_loop and event_loop.is_running():
                        cleanup = asyncio.run_coroutine_threadsafe(_cancel_pending_proxy_tasks(), event_loop)
                        try:
                            cleanup.result(timeout=5)
                        except Exception:
                            log.exception('Failed to drain Selenium Wire proxy tasks')
                        finally:
                            event_loop.call_soon_threadsafe(event_loop.stop)
                    if thread and thread.is_alive():
                        thread.join(timeout=5)
                    if event_loop and not event_loop.is_running() and not event_loop.is_closed():
                        event_loop.close()
                    self._wire_backend_stopped = True


class SeleniumSession:
    def __init__(self, identity=None):
        self.selenium = None
        self._browser_identity = identity

    def browser(self):
        if self.selenium and self._browser_identity is not None and self._browser_identity[0] and not owned_process(self._browser_identity, 0):
            self.quit()
        if not self.selenium:
            self.selenium = self.get_selenium()
            if self._browser_identity is not None:
                # UC launches a subprocess; a reused/pre-existing browser is not ours.
                for offset, pid in ((0, self.selenium.browser_pid), (2, self.selenium.service.process.pid)):
                    try:
                        proc = psutil.Process(pid)
                        if proc.ppid() == os.getpid():
                            self._browser_identity[offset:offset+2] = (pid, proc.create_time())
                    except psutil.NoSuchProcess:
                        pass  # A launcher can exit after handing off to another process.
        return self.selenium

    @staticmethod
    def get_selenium(conf=None):
        conf = driver_conf() if conf is None else conf
        resolved = resolve_driver_settings(conf)

        options = ChromeOptions()
        if resolved.get('binary_location'):
            options.binary_location = resolved["binary_location"]

        options.add_argument("--enable-unsafe-webgpu")
        options.add_argument("--start-maximized")
        options.add_argument("--disable-infobars")
        options.add_argument("--disable-extensions")
        options.add_argument("--ignore-certificate-errors")
        options.add_argument("--allow-insecure-localhost")
        wire_options = SeleniumWireOptions(**conf['seleniumwire_options'])

        driver_kwargs = {
            'version_main': resolved.get('version_main'),
            'headless': conf['headless'],
            'user_data_dir': conf['user_data_dir'],
            'options': options,
            'seleniumwire_options': wire_options,
        }
        if resolved.get('driver_executable_path'):
            driver_kwargs['driver_executable_path'] = resolved['driver_executable_path']
        if resolved.get('driver_cache_dir'):
            import undetected_chromedriver as uc
            uc.Patcher.data_path = resolved['driver_cache_dir']

        log.info(
            "Starting Selenium: browser=%s version_main=%s driver=%s cache=%s",
            resolved.get('binary_location'),
            resolved.get('version_main'),
            resolved.get('driver_executable_path') or 'auto',
            resolved.get('driver_cache_dir'),
        )
        driver = ManagedUndetectedChrome(**driver_kwargs)

        driver.maximize_window()  # force max

        return driver

    def quit(self):
        if self.selenium is not None:
            try:
                self.selenium.quit()
            finally:
                self.selenium = None


def owned_process(identity, offset):
    if identity is not None:
        pid, created = identity[offset:offset+2]
        if pid:
            try:
                proc = psutil.Process(int(pid))
                if proc.create_time() == created and proc.is_running():
                    return proc
            except psutil.NoSuchProcess:
                pass
    return None


class BrowserCommandError(RuntimeError):
    """The worker handled the request but the browser operation failed."""


class BrowserRetriesExhausted(BrowserCommandError):
    """All attempts failed and the browser worker needs to be replaced."""


def browser_processes(binary_location):
    """Find every process running the configured browser executable."""
    if not binary_location:
        return
    binary = os.path.normcase(os.path.realpath(binary_location))
    for proc in psutil.process_iter(['name']):
        if os.path.normcase(proc.info['name'] or '') != os.path.basename(binary):
            continue
        try:
            if os.path.normcase(os.path.realpath(proc.exe())) == binary:
                yield proc
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue


def terminate_processes(processes, timeout=5):
    if not processes:
        return
    log.warning('Closing browser processes after retry exhaustion: %s', sorted(p.pid for p in processes))
    for proc in processes:
        try:
            proc.terminate()
        except psutil.NoSuchProcess:
            pass
        except psutil.AccessDenied:
            log.warning('Cannot terminate browser process %s', proc.pid)
    _, alive = psutil.wait_procs(processes, timeout=timeout)
    for proc in alive:
        try:
            proc.kill()
        except psutil.NoSuchProcess:
            pass
        except psutil.AccessDenied:
            log.warning('Cannot kill browser process %s', proc.pid)
    if alive:
        _, remaining = psutil.wait_procs(alive, timeout=timeout)
        if remaining:
            log.error('Browser processes still running: %s', sorted(p.pid for p in remaining))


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


class BrowserSession(SeleniumSession):
    def ajax_requests(self,
                      content_type_filter='application/json',
                      url_pattern=None,
                      body_pattern=None,
                      status_code=None,
                      pretty_print=False,
                      limit=None):
        ajax = []
        for req in self.browser().requests:
            if not req.response:
                continue

            content_type = req.response.headers.get('Content-Type', '')
            if content_type_filter and content_type_filter not in content_type:
                continue

            if url_pattern and not re.compile(url_pattern).match(req.url):
                continue

            if status_code and req.response.status_code != status_code:
                continue

            req_body = req.body.decode('utf-8', errors='ignore')
            if body_pattern and not re.compile(body_pattern).match(req_body):
                continue

            body = decode(req.response.body, req.response.headers.get('Content-Encoding', 'identity'))
            ajax.append({
                'url': req.url,
                'status': req.response.status_code,
                'data': json.loads(body)

            })

            if limit and len(ajax) >= limit:
                break

        return ajax

    def close_selenium(self):
        """Gracefully resets Selenium by opening a fresh tab and closing all others."""
        if self.selenium is None:
            return
        try:
            # Step 1: Open a new tab and switch to it
            self.selenium.switch_to.new_window('tab')
            new_tab_handle = self.selenium.current_window_handle

            # Step 2: Close all other tabs/windows
            for handle in self.selenium.window_handles:
                if handle != new_tab_handle:
                    self.selenium.switch_to.window(handle)
                    self.selenium.close()

            # Step 3: Ensure we're on the new blank tab
            self.selenium.switch_to.window(new_tab_handle)
            self.selenium.get("about:blank")  # Optional: reset to a clean state

        except Exception as e:
            log.exception(f"close_browser: during tab cleanup: {e}")

        finally:
            # Quit to fully terminate WebDriver session and process
            try:
                # self.selenium.quit()
                log.debug("close_browser: WebDriver session terminated successfully.")
            except Exception as e:
                log.exception(f"close_browser: during close(): {e}")

class DriverInterface(BrowserClient, MacroRecorderDriver):
    def stop_owned(self):
        """Lifecycle cleanup: close only sessions/processes this daemon owns."""
        self.stop_chromium()
        recorders = self.owned_recorders()
        if recorders:
            self.kill_recorder(recorders)

    def emergency_stop(self):
        """Best-effort reap without the locks a wedged operation may hold.

        Process objects retain their creation identity. Shared browser identity
        is read without its multiprocessing lock only on this last-resort path;
        a torn pid/time pair fails the ownership check rather than killing an
        unrelated process. The lifecycle bounds this entire operation.
        """
        worker = self.selenium_worker
        processes = []
        if worker is not None and worker.pid:
            try:
                root = psutil.Process(worker.pid)
                if root.ppid() == os.getpid():
                    processes.extend(root.children(recursive=True))
                    processes.append(root)
            except psutil.NoSuchProcess:
                pass
        identity = self._browser_identity
        if identity is not None:
            raw = identity.get_obj()
            for offset in (0, 2):
                proc = owned_process(tuple(raw), offset)
                if proc is not None:
                    processes.append(proc)
        for proc in reversed(processes):
            try:
                proc.kill()
            except psutil.NoSuchProcess:
                pass
        for proc in tuple(self._recorders):
            if proc.poll() is None:
                proc.kill()
        if worker is not None:
            worker.join(timeout=0)

    def stop(self):
        if self.selenium_worker:
            self.stop_chromium()
        return super().stop()


    @staticmethod
    def get_window_title(pid):
        """Find window title for a given PID."""
        titles = []

        def enum_windows_callback(hwnd, pid_to_title):
            try:
                _, found_pid = win32process.GetWindowThreadProcessId(hwnd)
                if found_pid == pid and win32gui.IsWindowVisible(hwnd):
                    title = win32gui.GetWindowText(hwnd)
                    if title:
                        pid_to_title.append(title)
            except Exception:
                pass  # Some windows may not allow access

        win32gui.EnumWindows(enum_windows_callback, titles)
        return titles

    @staticmethod
    def check_process_and_window(executable_name = 'brave.exe', word = "Hero"):
        """Check if the process is running and window title contains the word."""
        for proc in psutil.process_iter(['pid', 'name']):
            try:
                if proc.info['name'] and proc.info['name'].lower() == executable_name.lower():
                    #print(f"Process {executable_name} found with PID {proc.pid}")
                    titles = DriverInterface.get_window_title(proc.pid)
                    for title in titles:
                        if word.lower() in title.lower():
                            #print(f"Window title containing '{word}': {title}")
                            return True
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        return False


player = DriverInterface()
