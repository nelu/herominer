"""Core game mechanics and logic coordinated via ZeroMQ and asyncio."""
import os
import signal

from . import state
from .config.opts import lifecycle_is_oslo
from .utils.bus import bus, send_control
from .utils.service import clear_shutdown, request_shutdown, GracefulExit
from .utils.session import status
from .web.websocket_server import SocketIOWebServer
from .utils.log import logger

log = logger(__name__)

_web_server = None
_lifecycle = None


def web_server():
    global _web_server
    if _web_server is None:
        _web_server = SocketIOWebServer()
    return _web_server


def _register_bus_rpcs():
    from .tasks.scheduler import handle_schedule_task

    def rpc_ping(_args):
        return {"pid": os.getpid()}

    def rpc_shutdown(_args):
        bus.mark_shutdown_requested()
        signal_shutdown("rpc")
        return {"stopping": True}

    def rpc_schedule_task(args):
        handle_schedule_task(args)
        return {"scheduled": True}

    bus.register_rpc("ping", rpc_ping)
    bus.register_rpc("shutdown", rpc_shutdown)
    bus.register_rpc("schedule_task", rpc_schedule_task)


def _install_signal_handlers():
    signal.signal(signal.SIGINT, signal_shutdown)
    signal.signal(signal.SIGTERM, signal_shutdown)


def _start_native():
    from .tasks import scheduler

    _install_signal_handlers()

    clear_shutdown()
    bus.start(bind_tcp=True, write_endpoint_file=True)
    _register_bus_rpcs()

    # Start web + Socket.IO server in background
    web_server().start()

    log.info("Hero Wars automation started.")
    status().set("started_at")

    try:
        scheduler.run_scheduled_tasks()
    except (KeyboardInterrupt, GracefulExit) as err:
        log.exception(f"start: KeyboardInterrupt/GracefulExit {err}")
        stop_workers()
        raise
    except Exception:
        stop_workers()
        raise
    finally:
        stop_workers()

    return True


def _start_oslo():
    global _lifecycle
    from .lifecycle import Lifecycle

    _install_signal_handlers()

    clear_shutdown()
    _register_bus_rpcs()

    lifecycle = Lifecycle(web_server=web_server())
    _lifecycle = lifecycle
    log.info("Hero Wars automation started.")
    status().set("started_at")
    try:
        return lifecycle.run()
    finally:
        _lifecycle = None


def start():
    if lifecycle_is_oslo():
        return _start_oslo()
    return _start_native()


def stop_workers():
    if _lifecycle is not None:
        _lifecycle.request_stop()
        return

    if _web_server is not None:
        _web_server.stop()
    from .driver import player as driver
    driver.stop()
    bus.stop()


def stop():
    """Signal shutdown locally and/or to a running daemon over ZeroMQ."""
    log.info("Signaling shutdown of Hero Wars automation.")
    resp = send_control("shutdown")
    if resp and resp.get("ok"):
        return True
    signal_shutdown()
    return True


def signal_shutdown(*args):
    log.info("signal_shutdown: {}".format(args))
    request_shutdown()
    if _lifecycle is not None:
        _lifecycle.request_stop()
    else:
        stop_workers()
    state.STOP_SIGNALED = True


if __name__ == "__main__":
    r = 0
    try:
        r = start()
    except Exception as e:
        log.error(f"Error: {e}")
        raise

    exit(int(r))
