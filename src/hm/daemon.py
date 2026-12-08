"""Core game mechanics and logic coordinated via ZeroMQ and asyncio."""
import os
import signal

from . import state
from .utils.bus import bus, send_control
from .utils.service import clear_shutdown, request_shutdown, GracefulExit
from .utils.session import status
from .web.websocket_server import SocketIOWebServer
from .utils.log import logger

log = logger(__name__)

httpserver = SocketIOWebServer()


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


def start():
    from .tasks import scheduler

    signal.signal(signal.SIGINT, signal_shutdown)
    signal.signal(signal.SIGTERM, signal_shutdown)

    clear_shutdown()
    bus.start(bind_tcp=True, write_endpoint_file=True)
    _register_bus_rpcs()

    # Start web + Socket.IO server in background
    httpserver.start()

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


def stop_workers():
    httpserver.stop()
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
