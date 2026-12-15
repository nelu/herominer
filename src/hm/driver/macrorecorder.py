import os
import subprocess
import threading
import time
from pathlib import Path

import pyperclip
import re

from .. import playback, state
from ..config.opts import CONF
from .config import write_coords
from ..utils import session
from ..utils.events import run_handle_events
from ..utils.log import logger

log = logger(__name__)


class MacroRecorderDriver:
    def __init__(self):
        self.run_inputs = {}
        self.process = None
        self.exit_result = None
        self.recorder_lock = threading.RLock()
        self._recorders = []  # Popen handles, including a resident launched idle
        self._playback_token = None
        self._cancelled_token = None
        self._current_macro = None

    def owned_recorders(self):
        with self.recorder_lock:
            self._recorders[:] = [p for p in self._recorders if p.poll() is None]
            return list(self._recorders)

    def recorder_status(self):
        with self.recorder_lock:
            busy = self._playback_token is not None
            return self.owned_recorders(), busy, self._current_macro if busy else None

    def start_recorder(self):
        with self.recorder_lock:
            if self._playback_token or self.owned_recorders() or self.is_running():
                raise RuntimeError('Macro Recorder is already in use')
            self._recorders.append(subprocess.Popen([CONF.driver.path]))

    def kill_recorder(self, expected):
        with self.recorder_lock:
            processes = self.owned_recorders()
            if not processes or processes != expected:
                raise RuntimeError('Macro Recorder session changed; try again')
            if self._playback_token:
                playback.revoke(self._playback_token)
                self._cancelled_token = self._playback_token
            for proc in processes:
                proc.terminate()
                proc.wait(timeout=5)

    def close_browser(self):
        return self.play_action(action="0_close-browser", timeout=10)

    def start(self, action):
        """Start the macro recorder with an action."""
        return self.play_action(action, timeout=CONF.driver.play_timeout)

    def stop(self):
        log.debug("stop: Closing macro recorder.")
        self.close_browser()

        r = self.close()
        if r:
            if self.process:
                self.process.terminate()

                try:
                    if self.process.stdout:
                        self.process.stdout.close()
                    if self.process.stderr:
                        self.process.stderr.close()
                    if self.process.stdin:
                        self.process.stdin.close()
                except Exception as e:
                    log.warning(f"stop: Failed to close process I/O streams: {e}")

            still_running = self.is_running()
            if still_running:
                log.warning("stop: Macro recorder is still running, terminating.")
                still_running.terminate()

            log.debug("stop: Macro recorder closed.")
            self.process = None

        return r

    def is_running(self):
        import psutil
        """Check if the process is running based on its executable path."""
        for process in psutil.process_iter(['exe', 'pid']):
            try:
                if process.info['exe'] and process.info['exe'].lower() == CONF.driver.path.lower():
                    return process
            except psutil.ZombieProcess as e:
                log.warning(f"is_running: Zombie process found: {e}")
                return process
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue  # Skip processes we can't access
        return None

    def restart(self, action="0_close_browser"):
        """Restart the macro recorder."""
        self.stop()
        return self.start(action)

    def click(self, coords):

        r = write_coords(coords) and self.start("click")
        r or log.warning("click: Macro recorder click failed.")
        return r

    def get_regex_pattern(self, text):
        # Split into words to insert flexible punctuation and spacing
        words = re.findall(r'\w+', text)

        # Build pattern with optional punctuation and whitespace between words
        pattern = r'[.,!?]*\s*'.join(map(re.escape, words))

        # Optionally allow punctuation at the end too
        pattern = rf"{pattern}[.,!?]*"

        return pattern

    def to_clipboard(self, content):
        pyperclip.copy(content)
        return self

    def write_run_inputs(self, entries):
        for file, data in entries.items():
            session.persist(file, data)
        return self

    def set_run_inputs(self, entries):
        self.run_inputs.update(entries)
        return self

    def close(self):
        """Close the macro recorder."""
        r = subprocess.run([f"{CONF.driver.path}", "-close"])
        time.sleep(1)
        return r

    def play_file(self, filename):
        """Play a macro file."""
        FILE = os.path.abspath(Path(CONF.paths.data_dir) / CONF.resolution / f"{filename}.mrf")
        if not os.path.isfile(FILE):
            raise FileNotFoundError(f"Macro file not found: {FILE}")

        cmd = [f"{CONF.driver.path}", "-play", FILE]

        log.debug(f"playback: {filename} - {cmd}")

        DETACHED_PROCESS = 0x00000008

        process = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=DETACHED_PROCESS,
            universal_newlines=True,
            bufsize=1,
            text=True
        )
        self._current_macro = FILE
        return process

    def play_action(self, action="0_close_browser", timeout: float = 900):
        if state.STOP_SIGNALED:
            return False

        try:
            token = playback.begin(timeout)
        except playback.CallbackError as exc:
            log.warning('play_action: %s', exc.code)
            return False

        launched = False
        completed = False
        try:
            self.write_run_inputs(self.run_inputs)
            run_handle_events()
            self.exit_result = None
            with self.recorder_lock:
                self.owned_recorders()
                playback.arm(token)
                self.process = self.play_file(action)
                self._recorders.append(self.process)
                self._playback_token = token
                launched = True
            start_time = time.monotonic()

            run_state, value = playback.wait_for_completion(token, timeout, stop_check=run_handle_events)
            if run_state == 'finished':
                self.exit_result = value
            else:
                elapsed_time = time.monotonic() - start_time
                log.warning(f"play_action: {action} timed out - {elapsed_time:.1f}s. Terminating process {self.process.pid}")

                return False











            self.run_inputs = {}
            completed = True

            return (isinstance(self.exit_result, str)
                    and (self.exit_result.isnumeric() and int(self.exit_result) or self.exit_result)
                    or self.exit_result)

        finally:
            with self.recorder_lock:
                playback.revoke(token)
                self._current_macro = None
                if launched and not completed and self._cancelled_token != token:
                    self._terminate_playback()  # failure intentionally leaves 'stopping' in place
                self._playback_token = self._cancelled_token = None
                playback.release(token)

    def _terminate_playback(self):
        """The -play process can hand off to a resident player. Wait for both."""
        import psutil
        if self.process is not None:
            self.process.terminate()
            self.process.wait(timeout=5)
        executable = os.path.normcase(os.path.abspath(CONF.driver.path))
        for proc in psutil.process_iter(['name']):
            if os.path.normcase(proc.info['name'] or '') != os.path.basename(executable):
                continue
            try:
                if os.path.normcase(proc.exe()) == executable:
                    proc.terminate()
                    proc.wait(timeout=5)
            except psutil.NoSuchProcess:
                pass

