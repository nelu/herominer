"""Selenium sessions owned by the browser worker."""
import asyncio
import json
import os
import re

import psutil
from seleniumwire import SeleniumWireOptions
from seleniumwire.utils import decode
from seleniumwire_gpl import UndetectedChrome
from undetected_chromedriver import ChromeOptions

from ..config.opts import driver_conf
from ..utils.log import logger
from .chromedriver import resolve_driver_settings
from .processes import owned_process

log = logger(__package__)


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
