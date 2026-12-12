import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from hm import daemon, lifecycle as lifecycle_mod, settings
from hm.utils import bus as bus_mod
from hm.utils.bus import send_control
from hm.web.websocket_server import SocketIOWebServer


class _FakeFacility(lifecycle_mod._Service):
    def __init__(self, name, record, lock, ready, *args, **kwargs):
        super().__init__(**kwargs)
        self.name = name
        self._record = record
        self._record_lock = lock
        self._ready = ready

    def _start(self):
        with self._record_lock:
            self._record.append(("start", self.name))
        self._ready.set()

    def _stop(self):
        with self._record_lock:
            self._record.append(("stop", self.name))


class LifecycleOrderTests(unittest.TestCase):
    def test_start_and_stop_order(self):
        record = []
        lock = threading.Lock()
        ready = {name: threading.Event() for name in ("bus", "web", "jobs", "driver")}

        def factory(name):
            return lambda *args, **kwargs: _FakeFacility(
                name, record, lock, ready[name], *args, **kwargs
            )

        with patch.multiple(
            lifecycle_mod,
            BusService=factory("bus"),
            WebService=factory("web"),
            JobService=factory("jobs"),
            DriverService=factory("driver"),
        ):
            lifecycle = lifecycle_mod.Lifecycle(web_server=object())
            lifecycle.start()
            for event in ready.values():
                self.assertTrue(event.wait(5))
            lifecycle.stop()

        starts = [name for action, name in record if action == "start"]
        stops = [name for action, name in record if action == "stop"]
        self.assertEqual(starts, ["bus", "web", "jobs", "driver"])
        self.assertEqual(stops, ["web", "jobs", "driver", "bus"])

    def test_stop_is_idempotent(self):
        record = []
        lock = threading.Lock()
        ready = {name: threading.Event() for name in ("bus", "web", "jobs", "driver")}

        def factory(name):
            return lambda *args, **kwargs: _FakeFacility(
                name, record, lock, ready[name], *args, **kwargs
            )

        with patch.multiple(
            lifecycle_mod,
            BusService=factory("bus"),
            WebService=factory("web"),
            JobService=factory("jobs"),
            DriverService=factory("driver"),
        ):
            lifecycle = lifecycle_mod.Lifecycle(web_server=object())
            lifecycle.start()
            for event in ready.values():
                self.assertTrue(event.wait(5))
            lifecycle.stop()
            lifecycle.stop()

        stops = [name for action, name in record if action == "stop"]
        self.assertEqual(stops, ["web", "jobs", "driver", "bus"])


class ShutdownReplyTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(
            patch.multiple(
                settings,
                PROFILE_DIR=self.root / "profile",
                BUS_HOST="127.0.0.1",
                BUS_CTRL_PORT=0,
                BUS_PUB_PORT=0,
                BUS_LOG_PORT=0,
            )
        )
        bus_mod.bus.reset_for_tests()
        self.addCleanup(bus_mod.bus.reset_for_tests)

    def test_shutdown_reply_is_sent_before_bus_stops(self):
        bus = bus_mod.bus
        bus.start(bind_tcp=True, write_endpoint_file=True)
        endpoint = bus.endpoints["ctrl"]

        def rpc_shutdown(_args):
            bus.mark_shutdown_requested()
            return {"stopping": True}

        bus.register_rpc("shutdown", rpc_shutdown)
        result = {}

        def client():
            result["response"] = send_control("shutdown", endpoint=endpoint)

        def stopper():
            self.assertTrue(bus.wait_shutdown_reply(timeout=5))
            result["reply_seen"] = True
            bus.stop()

        client_thread = threading.Thread(target=client)
        client_thread.start()
        self.assertTrue(bus._shutdown_requested.wait(5))
        stop_thread = threading.Thread(target=stopper)
        stop_thread.start()
        client_thread.join(timeout=5)
        stop_thread.join(timeout=5)

        self.assertEqual(result.get("response"), {"ok": True, "result": {"stopping": True}})
        self.assertTrue(result.get("reply_seen"))
        self.assertFalse(bus.running)

    def test_wait_shutdown_reply_without_request_returns_immediately(self):
        started = time.monotonic()
        self.assertTrue(bus_mod.bus.wait_shutdown_reply(timeout=5))
        self.assertLess(time.monotonic() - started, 1)


class LifecycleShutdownIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(
            patch.multiple(
                settings,
                PROFILE_DIR=self.root / "profile",
                BUS_HOST="127.0.0.1",
                BUS_CTRL_PORT=0,
                BUS_PUB_PORT=0,
                BUS_LOG_PORT=0,
            )
        )
        bus_mod.bus.reset_for_tests()
        self.addCleanup(bus_mod.bus.reset_for_tests)

    def test_run_stops_after_shutdown_rpc_reply(self):
        server = SocketIOWebServer(host="127.0.0.1", port=0)
        lifecycle = lifecycle_mod.Lifecycle(web_server=server)

        def rpc_shutdown(_args):
            bus_mod.bus.mark_shutdown_requested()
            lifecycle.request_stop()
            return {"stopping": True}

        bus_mod.bus.register_rpc("shutdown", rpc_shutdown)
        record = []
        lock = threading.Lock()

        def fake(name):
            return lambda *args, **kwargs: _FakeFacility(
                name, record, lock, threading.Event(), *args, **kwargs
            )

        with patch.multiple(
            lifecycle_mod, JobService=fake("jobs"), DriverService=fake("driver")
        ):
            thread = threading.Thread(target=lifecycle.run)
            thread.start()
            endpoint = None
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                endpoint = bus_mod.bus.endpoints["ctrl"]
                if endpoint:
                    break
                time.sleep(0.02)
            self.assertIsNotNone(endpoint)
            response = send_control("shutdown", endpoint=endpoint)
            thread.join(timeout=10)

        self.assertEqual(response, {"ok": True, "result": {"stopping": True}})
        self.assertFalse(thread.is_alive())
        self.assertFalse(bus_mod.bus.running)


class DaemonDelegationTests(unittest.TestCase):
    def test_stop_workers_requests_stop_when_lifecycle_active(self):
        class _Lifecycle:
            requested = False

            def request_stop(self):
                self.requested = True

        lifecycle = _Lifecycle()
        with patch.object(daemon, "_lifecycle", lifecycle), patch.object(
            daemon, "_web_server", None
        ):
            daemon.stop_workers()
        self.assertTrue(lifecycle.requested)


class BlockedFacilityTests(unittest.TestCase):
    def test_driver_stop_is_bounded(self):
        release = threading.Event()
        service = lifecycle_mod.DriverService(budget=0.1)
        with patch("hm.driver.player.stop", side_effect=lambda: release.wait(5)):
            started = time.monotonic()
            service._stop()
            elapsed = time.monotonic() - started
        release.set()
        self.assertLess(elapsed, 2)


class StoppableWebServerTests(unittest.TestCase):
    def test_web_server_thread_stops(self):
        server = SocketIOWebServer(host="127.0.0.1", port=0)
        server.start()
        thread = server._server_thread
        self.assertIsNotNone(thread)
        assert thread is not None
        self.assertTrue(thread.is_alive())
        server.stop()
        self.assertFalse(thread.is_alive())


if __name__ == "__main__":
    unittest.main()
