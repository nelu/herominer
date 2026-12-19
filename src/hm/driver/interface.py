"""Combined browser and Macro Recorder interface."""
import os

import psutil
import win32gui
import win32process

from .client import BrowserClient
from .macrorecorder import MacroRecorderDriver
from .processes import owned_process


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
    def check_process_and_window(executable_name='brave.exe', word="Hero"):
        """Check if the process is running and window title contains the word."""
        for proc in psutil.process_iter(['pid', 'name']):
            try:
                if proc.info['name'] and proc.info['name'].lower() == executable_name.lower():
                    titles = DriverInterface.get_window_title(proc.pid)
                    for title in titles:
                        if word.lower() in title.lower():
                            return True
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        return False
