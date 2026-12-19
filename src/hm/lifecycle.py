"""One supervised, single-use daemon lifetime on oslo.service's threading backend.

Policy and deadline objects are deliberately independent of settings and logging
configuration. Later migrations can supply typed options and a StopWatch clock.
Only the process entry point supplies ``force_exit``; library callers never exit
their host process implicitly.
"""
from __future__ import annotations

from dataclasses import dataclass
import os
import threading
import time

from oslo_service.backend import BackendType, init_backend

init_backend(BackendType.THREADING)

from oslo_service import service  # noqa: E402

from .config.opts import CONF  # noqa: E402
from .utils.bus import bus  # noqa: E402
from .utils.log import logger  # noqa: E402
from .utils.service import GracefulExit  # noqa: E402

log = logger(__name__)


@dataclass(frozen=True)
class LifecyclePolicy:
    shutdown_timeout: float = 10.0
    stage_timeout: float = 2.0
    startup_timeout: float = 30.0
    exit_reserve: float = 1.0

    def __post_init__(self):
        if min(self.shutdown_timeout, self.stage_timeout, self.startup_timeout) <= 0:
            raise ValueError("Lifecycle timeouts must be positive")
        if not 0 <= self.exit_reserve < self.shutdown_timeout:
            raise ValueError("Exit reserve must fit within the shutdown timeout")


class Deadline:
    def __init__(self, seconds):
        self.started = time.monotonic()
        self.seconds = seconds

    def remaining(self):
        return max(0.0, self.seconds - self.elapsed())

    def elapsed(self):
        return time.monotonic() - self.started


class _Service(service.Service):
    """Adapters report readiness/failure and actual completion, not just requests."""

    name = "service"

    def __init__(self, owner):
        super().__init__()
        self.owner = owner
        self.ready = threading.Event()
        self.exited = threading.Event()
        self.stopped = threading.Event()
        self.error = None
        self.cleaned = False
        self.deadline = None
        self._stop_lock = threading.Lock()
        self._stop_started = False

    def start(self):
        try:
            if not self.owner.shutdown_requested:
                self._start()
        except BaseException as exc:
            self.error = exc
            self.owner.fail(self.name, exc)
        finally:
            self.ready.set()
            self.exited.set()

    def stop(self, graceful=False):
        with self._stop_lock:
            if self._stop_started:
                return
            self._stop_started = True
        try:
            if self.name != "jobs":
                self.exited.wait()
            self._stop()
            super().stop(graceful)
            self.cleaned = True
        except BaseException as exc:
            self.error = exc
            self.owner.fail(self.name, exc)
        finally:
            self.stopped.set()

    def _start(self):
        pass

    def _stop(self):
        pass

    def remaining(self):
        return min(self.owner.remaining(), self.deadline.remaining()) if self.deadline else self.owner.remaining()


class BusService(_Service):
    name = "bus"

    def _start(self):
        bus.on_failure = self.owner.fail
        bus.start(bind_tcp=True, write_endpoint_file=True)

    def _stop(self):
        received = bus.wait_shutdown_reply(timeout=self.remaining() / 2)
        if not bus.stop(timeout=self.remaining()):
            raise TimeoutError("Bus loop did not exit")
        if not received:
            raise TimeoutError("Shutdown RPC receipt was not confirmed")


class WebService(_Service):
    name = "web"

    def _start(self):
        if self.owner.web_server is None:
            from .web.websocket_server import SocketIOWebServer
            self.owner.web_server = SocketIOWebServer()
        self.owner.web_server.on_failure = self.owner.fail
        if not self.owner.shutdown_requested:
            self.owner.web_server.start()

    def _stop(self):
        if self.owner.web_server is not None:
            self.owner.web_server.stop()


class JobService(_Service):
    name = "jobs"

    def _start(self):
        from .tasks import scheduler

        scheduler.run_scheduled_tasks(
            stop_event=self.owner.shutdown_event, ready_event=self.ready
        )
        if not self.owner.shutdown_requested:
            raise RuntimeError("Scheduler exited unexpectedly")

    def _stop(self):
        from .tasks import scheduler

        scheduler.stop_scheduler()
        # Includes the executor's actual completion, even after asyncio cancellation.
        self.exited.wait()


class DriverService(_Service):
    name = "driver"

    def _stop(self):
        from .driver.runtime import player

        player.stop_owned()


class Lifecycle:
    """Owns facilities, ordered startup, one stop deadline and an exit watchdog."""

    def __init__(self, web_server=None, conf=CONF, policy=None, force_exit=None,
                 on_timeout=None, shutdown_event=None):
        self.policy = policy or LifecyclePolicy()
        self.conf = conf
        self.web_server = web_server
        self.force_exit = force_exit
        self.on_timeout = on_timeout
        self.state = "new"
        self.exit_code = 0
        self.blocked = []
        self._lock = threading.RLock()
        self.shutdown_event = shutdown_event if shutdown_event is not None else threading.Event()
        self._stopped = threading.Event()
        self._watchdog_cancel = threading.Event()
        self._forced = threading.Event()
        self._deadline = None
        self._launcher = None
        self._start_order = []
        self._facilities = []
        self._startup_finished = threading.Event()
        self._stop_order = []
        self._stop_owner = None
        self._cleanup_threads = []
        self._timeout_reported = False
        self._emergency_started = threading.Event()

    @property
    def shutdown_requested(self):
        return self.shutdown_event.is_set()

    @property
    def stopping(self):
        return self.state in ("stopping", "stopped", "failed")

    def remaining(self):
        return self._deadline.remaining() if self._deadline else self.policy.shutdown_timeout

    def request_stop(self):
        with self._lock:
            if self._deadline is None:
                self._deadline = Deadline(self.policy.shutdown_timeout)
                threading.Thread(target=self._watchdog, name="hm-shutdown-watchdog",
                                 daemon=True).start()
            self.shutdown_event.set()

    def fail(self, facility, exc):
        self.exit_code = self.exit_code or 1
        self.request_stop()
        log.error("%s: lifecycle failure: %s", facility, exc)

    def _overrun(self, facility):
        assert self._deadline is not None
        self.exit_code = 2
        if facility not in self.blocked:
            self.blocked.append(facility)
        # A diagnostic callback must never hold up shutdown or the watchdog.
        if not self._timeout_reported:
            self._timeout_reported = True
            if self.on_timeout:
                threading.Thread(target=self.on_timeout,
                                 args=(facility, self._deadline.elapsed()),
                                 name="hm-shutdown-report", daemon=True).start()
        log.warning("shutdown: %s blocked; elapsed=%.3fs remaining=%.3fs",
                    facility, self._deadline.elapsed(), self.remaining())

    def _watchdog(self):
        if self._watchdog_cancel.wait(max(0.0, self.remaining() - 2 * self.policy.exit_reserve)):
            return
        # Reaping, diagnostics and even stderr writes may block. None runs on
        # the watchdog thread that enforces the final process deadline.
        self._emergency_reap()
        def report():
            message = ("shutdown: hard deadline approaching; blocked="
                       + ",".join(self.blocked or [self.state]) + "\n")
            os.write(2, message.encode("utf-8"))
        threading.Thread(target=report, name="hm-forced-exit-log", daemon=True).start()
        # Leave the final reserve for Windows to complete process termination.
        if self._watchdog_cancel.wait(max(0.0, self.remaining() - self.policy.exit_reserve)):
            return
        self.exit_code = 2
        self._forced.set()
        if self.force_exit:
            self.force_exit(2)

    def _emergency_reap(self):
        if self._emergency_started.is_set():
            return
        self._emergency_started.set()
        def reap():
            try:
                from .driver.runtime import player
                player.emergency_stop()
            except BaseException:
                log.exception("shutdown: emergency driver cleanup failed")
        thread = threading.Thread(target=reap, name="hm-emergency-reap", daemon=True)
        self._cleanup_threads.append(thread)
        thread.start()

    def start(self):
        with self._lock:
            if self.state == "running":
                return self
            if self.state != "new":
                raise RuntimeError("Lifecycle is single-use or already starting")
            self.state = "starting"
            self._launcher = service.Launcher(self.conf)

        startup = Deadline(self.policy.startup_timeout)
        try:
            facilities = [BusService(self), WebService(self), JobService(self), DriverService(self)]
            self._facilities = facilities
            for facility in facilities:
                if self.shutdown_requested:
                    break
                self._start_order.append(facility)
                self._launcher.launch_service(facility)
                while not facility.ready.wait(min(0.05, startup.remaining())):
                    if self.shutdown_requested:
                        break
                    if not startup.remaining():
                        raise TimeoutError(f"{facility.name}: startup deadline expired")
                if facility.error or self.shutdown_requested:
                    break
            if not self.shutdown_requested:
                self.state = "running"
        except BaseException as exc:
            self.fail("startup", exc)
        finally:
            self._startup_finished.set()
        return self

    def run(self):
        if self.state == "new":
            self.start()
        try:
            self.shutdown_event.wait()
        except (KeyboardInterrupt, GracefulExit):
            self.request_stop()
        finally:
            self.stop()
        if self.exit_code and self.force_exit and not self._watchdog_cancel.is_set():
            # Keep the process watchdog armed through Python's executor/child joins.
            self._forced.wait(self.remaining() + 0.1)
        return self.exit_code == 0

    def _bounded(self, name, callback, timeout):
        def run():
            try:
                callback()
            except BaseException as exc:
                self.fail(name, exc)

        thread = threading.Thread(target=run, name=f"hm-stop-{name}", daemon=True)
        self._cleanup_threads.append(thread)
        thread.start()
        thread.join(max(0.0, timeout))
        if thread.is_alive():
            self._overrun(name)
            return False
        return True

    def stop(self):
        self.request_stop()
        with self._lock:
            if self._stop_owner is not None:
                owner = self._stop_owner
            else:
                owner = None
                self._stop_owner = threading.get_ident()
                self.state = "stopping"
        if owner is not None:
            if owner != threading.get_ident():
                self._stopped.wait(self.remaining())
            return

        try:
            if self._launcher is not None:
                self._startup_finished.wait(min(self.policy.stage_timeout, self.remaining()))
            by_name = {s.name: s for s in self._start_order}
            # A supplied web server already owns signal subscriptions. Jobs can
            # acquire a browser before the no-op driver start adapter is reached.
            for facility in self._facilities:
                if facility.name not in by_name and (
                    (facility.name == "web" and self.web_server is not None)
                    or (facility.name == "driver" and "jobs" in by_name)
                ):
                    facility.exited.set()
                    by_name[facility.name] = facility
            self._stop_order = [by_name[n] for n in ("web", "jobs", "driver", "bus")
                                if n in by_name]
            for facility in self._stop_order:
                timeout = min(self.policy.stage_timeout,
                              max(0.0, self.remaining() - self.policy.exit_reserve))
                facility.deadline = Deadline(timeout)
                complete = self._bounded(facility.name, facility.stop, timeout)
                if facility.name == "driver" and (not complete or facility.error):
                    self._emergency_reap()

            if self._launcher:
                launcher = self._launcher
                def join():
                    launcher.stop()
                    # The threading backend can discard its own thread list on
                    # stop. Our completion events remain authoritative.
                    for facility in self._start_order:
                        facility.exited.wait()
                    launcher.wait()

                self._bounded("launcher", join,
                              max(0.0, self.remaining() - self.policy.exit_reserve))

            if (all(not t.is_alive() for t in self._cleanup_threads)
                    and all(s.cleaned for s in self._stop_order)):
                self._watchdog_cancel.set()
            self.state = "failed" if self.exit_code else "stopped"
        finally:
            self._stopped.set()
