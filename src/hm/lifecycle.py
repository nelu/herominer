"""Supervised daemon lifecycle built on the oslo.service threading backend."""
from __future__ import annotations

import threading

from oslo_service.backend import BackendType, init_backend

init_backend(BackendType.THREADING)

from oslo_service import service  # noqa: E402

from .config.opts import CONF  # noqa: E402
from .utils.bus import bus  # noqa: E402
from .utils.log import logger  # noqa: E402
from .utils.service import GracefulExit  # noqa: E402

log = logger(__name__)

DEFAULT_STOP_BUDGET = 5.0
BUS_REPLY_BUDGET = 2.0
START_GATE_TIMEOUT = 30.0


class _Service(service.Service):
    """Idempotent oslo.service adapter for one daemon facility."""

    name = "service"

    def __init__(self, start_gate=None, ready_gate=None) -> None:
        super().__init__()
        self._stop_lock = threading.Lock()
        self._stopped = False
        self._start_gate = start_gate
        self._ready_gate = ready_gate

    def start(self) -> None:
        if self._start_gate is not None and not self._start_gate.wait(START_GATE_TIMEOUT):
            log.warning("%s: start gate timed out", self.name)
        try:
            self._start()
        except Exception:
            log.exception("%s: start failed", self.name)
        finally:
            if self._ready_gate is not None:
                self._ready_gate.set()

    def stop(self, graceful: bool = False) -> None:
        with self._stop_lock:
            if self._stopped:
                return
            self._stopped = True
        try:
            self._stop()
        except Exception:
            log.exception("%s: stop failed", self.name)
        finally:
            super().stop(graceful)

    def _start(self) -> None:
        pass

    def _stop(self) -> None:
        pass


class BusService(_Service):
    name = "bus"

    def _start(self) -> None:
        bus.start(bind_tcp=True, write_endpoint_file=True)

    def _stop(self) -> None:
        if not bus.wait_shutdown_reply(timeout=BUS_REPLY_BUDGET):
            log.warning("shutdown: bus RPC reply was not observed before stop")
        bus.stop()


class WebService(_Service):
    name = "web"

    def __init__(self, server, budget: float = DEFAULT_STOP_BUDGET, **kwargs) -> None:
        super().__init__(**kwargs)
        self._server = server
        self._budget = budget
        self._server_lock = threading.Lock()

    def _start(self) -> None:
        with self._server_lock:
            if self._stopped:
                log.info("web: start skipped; shutdown already requested")
                return
            self._server.start()

    def _stop(self) -> None:
        with self._server_lock:
            done = threading.Event()

            def run() -> None:
                try:
                    self._server.stop()
                finally:
                    done.set()

            thread = threading.Thread(target=run, name="hm-web-stop", daemon=True)
            thread.start()
            if not done.wait(self._budget):
                log.warning(
                    "shutdown: web server did not stop within %.1fs", self._budget
                )


class JobService(_Service):
    name = "jobs"

    def __init__(self, budget: float = DEFAULT_STOP_BUDGET, **kwargs) -> None:
        super().__init__(**kwargs)
        self._budget = budget
        self._done = threading.Event()
        self._stop_event = threading.Event()

    def _start(self) -> None:
        from .tasks import scheduler

        if self._ready_gate is not None:
            self._ready_gate.set()
        try:
            scheduler.run_scheduled_tasks(stop_event=self._stop_event)
        except (KeyboardInterrupt, GracefulExit) as err:
            log.info("jobs: scheduler stopped: %s", err)
        except Exception:
            log.exception("jobs: scheduler failed")
        finally:
            self._done.set()

    def _stop(self) -> None:
        from .tasks import scheduler

        self._stop_event.set()
        scheduler.stop_scheduler()
        if not self._done.wait(self._budget):
            log.warning(
                "shutdown: job runner did not stop within %.1fs", self._budget
            )


class DriverService(_Service):
    name = "driver"

    def __init__(self, budget: float = DEFAULT_STOP_BUDGET, **kwargs) -> None:
        super().__init__(**kwargs)
        self._budget = budget

    def _stop(self) -> None:
        from .driver import player

        done = threading.Event()

        def run() -> None:
            try:
                player.stop()
            except Exception:
                log.exception("driver: stop failed")
            finally:
                done.set()

        thread = threading.Thread(target=run, name="hm-driver-stop", daemon=True)
        thread.start()
        if not done.wait(self._budget):
            log.warning(
                "shutdown: driver did not stop within %.1fs", self._budget
            )


class Lifecycle:
    """Owns start order, bounded stop order, and shutdown acknowledgement."""

    def __init__(self, web_server, conf=CONF, stop_budget: float = DEFAULT_STOP_BUDGET) -> None:
        self._conf = conf
        self._web_server = web_server
        self._stop_budget = stop_budget
        self._lock = threading.RLock()
        self._shutdown = threading.Event()
        self._stopped = threading.Event()
        self._stopping = False
        self._stop_owner: int | None = None
        self._launcher = None
        self._start_order: list[_Service] = []
        self._stop_order: list[_Service] = []

    def request_stop(self) -> None:
        """Request shutdown without performing it on the caller's thread."""
        self._shutdown.set()

    @property
    def stopping(self) -> bool:
        return self._stopping

    def start(self) -> "Lifecycle":
        with self._lock:
            if self._launcher is not None:
                return self

            self._launcher = service.Launcher(self._conf)

            bus_ready = threading.Event()
            web_ready = threading.Event()
            jobs_ready = threading.Event()

            bus_service = BusService(ready_gate=bus_ready)
            web_service = WebService(
                self._web_server,
                self._stop_budget,
                start_gate=bus_ready,
                ready_gate=web_ready,
            )
            job_service = JobService(
                self._stop_budget, start_gate=web_ready, ready_gate=jobs_ready
            )
            driver_service = DriverService(
                self._stop_budget, start_gate=jobs_ready
            )

            self._start_order = [bus_service, web_service, job_service, driver_service]
            self._stop_order = [web_service, job_service, driver_service, bus_service]
            for facility in self._start_order:
                self._launcher.launch_service(facility)
        return self

    def run(self) -> bool:
        self.start()
        try:
            while not self._shutdown.wait(0.25):
                pass
        except (KeyboardInterrupt, GracefulExit) as err:
            log.info("lifecycle: interrupted: %s", err)
        finally:
            self.stop()
        return True

    def stop(self) -> None:
        with self._lock:
            if self._stopping:
                if self._stop_owner == threading.get_ident():
                    return
                already_stopping = True
            else:
                self._stopping = True
                self._stop_owner = threading.get_ident()
                already_stopping = False

        if already_stopping:
            self._stopped.wait(self._stop_budget * 2)
            return

        launcher = self._launcher
        if launcher is None:
            self._stopped.set()
            return

        try:
            for facility in self._stop_order:
                facility.stop()

            launcher.services.done.set()
            launcher.services.tg.stop()

            waiter = threading.Thread(
                target=self._wait_launcher, name="hm-lifecycle-join", daemon=True
            )
            waiter.start()
            waiter.join(self._stop_budget)
            if waiter.is_alive():
                log.warning(
                    "shutdown: lifecycle threads still running after %.1fs",
                    self._stop_budget,
                )
        finally:
            self._stopped.set()

    def _wait_launcher(self) -> None:
        launcher = self._launcher
        if launcher is None:
            return
        try:
            launcher.wait()
        except Exception:
            log.exception("lifecycle: error while joining services")
