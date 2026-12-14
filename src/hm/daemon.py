"""Core game mechanics and logic coordinated via ZeroMQ and asyncio."""
import os
import signal
import threading

from . import state
from .utils.bus import bus, send_control
from .utils.service import clear_shutdown, SHUTDOWN_EVENT
from .utils.session import status
from .utils.log import logger

log = logger(__name__)

_lifecycle = None
_lifecycle_lock = threading.Lock()


def _register_bus_rpcs():
    from .tasks.scheduler import handle_schedule_task

    def rpc_ping(_args):
        return {"pid": os.getpid()}

    def rpc_shutdown(_args):
        signal_shutdown("rpc")
        return {"stopping": True}

    def rpc_schedule_task(args):
        handle_schedule_task(args)
        return {"scheduled": True}

    bus.register_rpc("ping", rpc_ping)
    bus.register_rpc("shutdown", rpc_shutdown)
    bus.register_rpc("schedule_task", rpc_schedule_task)


def _install_signal_handlers():
    previous = {}
    for sig in (signal.SIGINT, signal.SIGTERM):
        previous[sig] = signal.signal(sig, signal_shutdown)
    return previous


def start():
    global _lifecycle
    from .config.opts import is_initialized, load_config
    from .lifecycle import Lifecycle

    with _lifecycle_lock:
        if _lifecycle is not None:
            raise RuntimeError("Daemon is already active")
        lifecycle = Lifecycle(force_exit=os._exit, shutdown_event=SHUTDOWN_EVENT)
        _lifecycle = lifecycle
    previous = {}
    try:
        previous = _install_signal_handlers()
        if not is_initialized():
            load_config({})
        clear_shutdown()
        _register_bus_rpcs()
        lifecycle.start()
        if lifecycle.state == "running":
            log.info("Hero Wars automation started.")
            status().set("started_at")
        return lifecycle.run()
    except BaseException as exc:
        lifecycle.fail("daemon", exc)
        lifecycle.stop()
        return False
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
        with _lifecycle_lock:
            if lifecycle.state == "stopped":
                _lifecycle = None


def stop_workers():
    """Compatibility entry point; the lifecycle is the sole teardown owner."""
    if _lifecycle is not None:
        signal_shutdown()


def stop():
    """Signal shutdown locally and/or to a running daemon over ZeroMQ."""
    log.info("Signaling shutdown of Hero Wars automation.")
    resp = send_control("shutdown")
    if resp and resp.get("ok"):
        return True
    signal_shutdown()
    return True


def signal_shutdown(*args):
    # Signal callbacks must not acquire logging, driver or transport locks.
    SHUTDOWN_EVENT.set()
    state.STOP_SIGNALED = True
    if _lifecycle is not None:
        _lifecycle.request_stop()


if __name__ == "__main__":
    r = 0
    try:
        r = start()
    except Exception as e:
        log.error(f"Error: {e}")
        raise

    exit(0 if r else 1)
