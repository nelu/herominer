"""Read-only metrics for the host running the dashboard."""
import csv
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path

import psutil

import hm

from ..config.opts import CONF
from ..driver.control import ResourceSampler
from ..timeutil import app_tz


APP_DIRECTORY = Path(hm.__file__).resolve().parent


def read_metric(read):
    try:
        return read()
    except (OSError, psutil.Error, NotImplementedError):
        return None


class ApplicationResources:
    """Measure the main application process on the driver sampling cadence."""

    def __init__(self):
        self.sampler = ResourceSampler()
        self.identity = None

    def snapshot(self):
        if self.identity is None:
            self.identity = read_metric(self._current_identity)
        return self.sampler.snapshot(*self.identity) if self.identity is not None else {}

    @staticmethod
    def _current_identity():
        process = psutil.Process()
        return process.pid, process.create_time()


def system_snapshot(*, cpu=None, gpu=None, resources=None):
    now = datetime.now().astimezone()
    app_zone = app_tz()
    application = now.astimezone(app_zone)
    disk = read_metric(lambda: psutil.disk_usage(str(APP_DIRECTORY)))
    memory = read_metric(psutil.virtual_memory)
    boot_time = read_metric(psutil.boot_time)
    return {
        'time': now.isoformat(timespec='seconds'),
        'timezone': now.tzname(),
        'app_time': application.isoformat(timespec='seconds'),
        'app_timezone': app_zone.key,
        'app_timezone_configured': bool(CONF.timezone),
        'cpu': cpu,
        'cpu_count': read_metric(psutil.cpu_count),
        'memory': None if memory is None else memory.percent,
        'memory_total': None if memory is None else memory.total,
        'disk': None if disk is None else dict(percent=disk.percent, used=disk.used, total=disk.total),
        'gpu': gpu,
        'uptime': None if boot_time is None else max(0, int(now.timestamp() - boot_time)),
        'directory': str(APP_DIRECTORY),
        'data_directory': CONF.paths.data_dir,
        'resources': resources or {},
    }


def nvidia_gpus():
    def number(value):
        value = value.strip()
        return int(value) if value.isascii() and value.isdecimal() else None

    try:
        result = subprocess.run(
            ['nvidia-smi', '--query-gpu=name,utilization.gpu,memory.used,memory.total', '--format=csv,noheader,nounits'],
            capture_output=True, text=True, errors='replace', check=True, timeout=1,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
        return [dict(name=name.strip(), percent=number(usage), used_mib=number(used), total_mib=number(total))
                for name, usage, used, total in csv.reader(result.stdout.splitlines())] or None
    except (OSError, subprocess.SubprocessError, csv.Error, ValueError):
        return None


class GpuMonitor:
    """Refresh the optional GPU data without blocking dashboard updates."""

    def __init__(self):
        self.lock = threading.Lock()
        self.next_sample = 0
        self.running = False
        self.last = None

    def sample(self):
        with self.lock:
            if not self.running and time.monotonic() >= self.next_sample:
                self.running = True
                try:
                    threading.Thread(target=self.refresh, name='dashboard-gpu-probe', daemon=True).start()
                except RuntimeError:
                    self.next_sample = time.monotonic() + 10
                    self.running = False
            return self.last

    def refresh(self):
        result = None
        try:
            result = nvidia_gpus()
        finally:
            with self.lock:
                self.last = result
                self.next_sample = time.monotonic() + 10
                self.running = False
