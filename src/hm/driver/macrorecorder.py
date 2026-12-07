import os
import subprocess
import time
import json

import pyperclip
import re

from .. import playback, result, settings, state
from .config import write_coords
from ..utils import session
from ..utils.redis_helpers import redis_client
from ..utils.events import run_handle_events
from ..utils.log import logger

log = logger(__name__)


class MacroRecorderDriver:
    def __init__(self):
        self.run_inputs = {}
        self.process = None
        self.exit_result = None

    def close_browser(self):
        return self.play_action(action="0_close-browser", timeout=10)

    def start(self, action):
        """Start the macro recorder with an action."""
        return self.play_action(action, timeout=settings.ACTION_DRIVER_PLAY_TIMEOUT)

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
                if process.info['exe'] and process.info['exe'].lower() == settings.ACTION_DRIVER_LOCATION.lower():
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
        r = subprocess.run([f"{settings.ACTION_DRIVER_LOCATION}", "-close"])
        time.sleep(1)
        return r

    def play_file(self, filename):
        """Play a macro file."""
        FILE = os.path.normpath(os.path.join(settings.APP_ACTIONS_DIR, f"{filename}.mrf"))
        if not os.path.isfile(FILE):
            raise FileNotFoundError(f"Macro file not found: {FILE}")

        cmd = [f"{settings.ACTION_DRIVER_LOCATION}", "-play", FILE]

        log.debug(f"playback: {filename} - {cmd}")

        DETACHED_PROCESS = 0x00000008

        return subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=DETACHED_PROCESS,
            universal_newlines=True,
            bufsize=1,
            text=True
        )

    def handle_exit_flag(self, data):
        self.exit_result = data
        log.info(f"handle_exit_flag: received exit_flag with data: {data}")

    def play_action(self, action="0_close_browser", timeout=900):
        if state.STOP_SIGNALED:
            return False

        try:
            token = playback.begin(timeout)
        except playback.CallbackError as exc:
            log.warning('play_action: %s', exc.code)
            return False

        listener = None
        launched = False
        completed = False
        try:
            self.write_run_inputs(self.run_inputs)
            run_handle_events()
            self.exit_result = None
            # A fresh subscription cannot inherit queued completions from an old playback.
            listener = redis_client.pubsub()
            listener.subscribe(result.PLAY_RESULT)
            ack = listener.get_message(timeout=5)
            if not ack or ack['type'] != 'subscribe':
                raise RuntimeError('Macro result listener was not ready')
            playback.arm(token)
            self.process = self.play_file(action)
            launched = True
            start_time = time.monotonic()

            while self.exit_result is None:
                run_handle_events()
                msg = listener.get_message()
                if msg and msg['type'] == 'message':
                    payload = json.loads(msg['data'])
                    if payload['event'] == result.PLAY_RESULT:
                        self.handle_exit_flag(*payload['data'])
                if self.exit_result is not None:
                    break

                elapsed_time = time.monotonic() - start_time

                if elapsed_time > timeout:
                    log.warning(
                        f"play_action: {action} timed out - {elapsed_time:.1f}s. Terminating process {self.process.pid}")
                    return False

                #if self.process and self.process.poll() is not None:
                #   log.debug(f"play_action: {action} process {self.process.pid} exited early.")

                time.sleep(0.25)

            self.run_inputs = {}
            completed = True

            return (isinstance(self.exit_result, str)
                    and (self.exit_result.isnumeric() and int(self.exit_result) or self.exit_result)
                    or self.exit_result)

        finally:
            if listener:
                listener.close()
            playback.revoke(token)
            if launched and not completed:
                self._terminate_playback()  # failure intentionally leaves 'stopping' in place
            playback.release(token)

    def _terminate_playback(self):
        """The -play process can hand off to a resident player. Wait for both."""
        import psutil
        self.process.terminate()
        self.process.wait(timeout=5)
        executable = os.path.normcase(os.path.abspath(settings.ACTION_DRIVER_LOCATION))
        for proc in psutil.process_iter(['name']):
            if os.path.normcase(proc.info['name'] or '') != os.path.basename(executable):
                continue
            try:
                if os.path.normcase(proc.exe()) == executable:
                    proc.terminate()
                    proc.wait(timeout=5)
            except psutil.NoSuchProcess:
                pass
