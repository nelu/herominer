"""Browser process discovery, identity checks and termination."""
import os

import psutil

from ..utils.log import logger

log = logger(__package__)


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
