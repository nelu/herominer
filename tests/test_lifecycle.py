import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from hm import daemon, lifecycle as lifecycle_mod
from tests.config_helpers import config_overrides
from hm.utils import bus as bus_mod
from hm.utils.bus import send_control
from hm.utils.service import clear_shutdown
from hm.web.websocket_server import SocketIOWebServer


class _FakeFacility(lifecycle_mod._Service):
    def __init__(self, name, record, lock, ready, *args, **kwargs):
        super().__init__(*args, **kwargs)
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
            config_overrides(
                paths__profile_dir=str(self.root / "profile"),
                DEFAULT__bus_host="127.0.0.1",
                DEFAULT__bus_ctrl_port=0,
                DEFAULT__bus_pub_port=0,
                DEFAULT__bus_log_port=0,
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
            config_overrides(
                paths__profile_dir=str(self.root / "profile"),
                DEFAULT__bus_host="127.0.0.1",
                DEFAULT__bus_ctrl_port=0,
                DEFAULT__bus_pub_port=0,
                DEFAULT__bus_log_port=0,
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
        self.addCleanup(clear_shutdown)
        class _Lifecycle:
            requested = False

            def request_stop(self):
                self.requested = True

        lifecycle = _Lifecycle()
        with patch.object(daemon, "_lifecycle", lifecycle):
            daemon.stop_workers()
        self.assertTrue(lifecycle.requested)


class BlockedFacilityTests(unittest.TestCase):
    def test_driver_stop_is_bounded(self):
        release = threading.Event()
        policy = lifecycle_mod.LifecyclePolicy(shutdown_timeout=1, stage_timeout=.1,
                                               exit_reserve=.1)
        lifecycle = lifecycle_mod.Lifecycle(web_server=object(), policy=policy)
        facility = lifecycle_mod.DriverService(lifecycle)
        facility.start()
        lifecycle._start_order = [facility]
        with patch("hm.driver.runtime.player.stop_owned", side_effect=lambda: release.wait(5)), \
                patch("hm.driver.runtime.player.emergency_stop") as reap:
            started = time.monotonic()
            lifecycle.stop()
            elapsed = time.monotonic() - started
            release.set()
            self.assertTrue(facility.stopped.wait(1))
            reap.assert_called_once()
        lifecycle._watchdog_cancel.set()
        self.assertEqual(lifecycle.exit_code, 2)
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


class LifecycleFailureTests(unittest.TestCase):
    def test_daemon_rejects_reentry(self):
        with patch.object(daemon, '_lifecycle', object()):
            with self.assertRaisesRegex(RuntimeError, 'already active'):
                daemon.start()

    def test_stop_during_startup_does_not_start_dependent_services(self):
        release = threading.Event()
        entered = threading.Event()
        records = []

        class Fake(lifecycle_mod._Service):
            name = 'bus'

            def _start(self):
                records.append(('start', self.name))
                if self.name == 'web':
                    entered.set()
                    release.wait(3)

            def _stop(self):
                records.append(('stop', self.name))

        def factory(name):
            def create(owner):
                facility = Fake(owner)
                facility.name = name
                return facility
            return create

        with patch.multiple(lifecycle_mod, BusService=factory('bus'),
                            WebService=factory('web'), JobService=factory('jobs'),
                            DriverService=factory('driver')):
            lifecycle = lifecycle_mod.Lifecycle()
            thread = threading.Thread(target=lifecycle.run)
            thread.start()
            try:
                self.assertTrue(entered.wait(2))
                lifecycle.request_stop()
            finally:
                release.set()
                thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertEqual(records, [('start', 'bus'), ('start', 'web'),
                                   ('stop', 'web'), ('stop', 'bus')])

    def test_startup_failure_prevents_dependents_and_cleans_partial_start(self):
        from unittest.mock import Mock
        record = []

        class BrokenBus(lifecycle_mod._Service):
            name = 'bus'

            def _start(self):
                record.append('start-bus')
                raise OSError('fixture bind failure')

            def _stop(self):
                record.append('stop-bus')

        server = Mock()
        with patch.object(lifecycle_mod, 'BusService', BrokenBus):
            lifecycle = lifecycle_mod.Lifecycle(web_server=server)
            self.assertFalse(lifecycle.run())
        self.assertEqual(record, ['start-bus', 'stop-bus'])
        server.start.assert_not_called()
        server.stop.assert_called_once()
        self.assertEqual(lifecycle.exit_code, 1)
        self.assertTrue(lifecycle._watchdog_cancel.is_set())

    def test_concurrent_stop_shares_one_deadline_and_cleanup(self):
        release = threading.Event()
        entered = threading.Event()
        calls = []

        class Facility(lifecycle_mod._Service):
            name = 'web'

            def _stop(self):
                calls.append('stop')
                entered.set()
                release.wait(2)

        lifecycle = lifecycle_mod.Lifecycle()
        facility = Facility(lifecycle)
        facility.start()
        lifecycle._start_order = [facility]
        first = threading.Thread(target=lifecycle.stop)
        second = threading.Thread(target=lifecycle.stop)
        first.start()
        self.assertTrue(entered.wait(2))
        deadline = lifecycle._deadline
        second.start()
        release.set()
        first.join(2)
        second.join(2)
        self.assertFalse(first.is_alive() or second.is_alive())
        self.assertIs(lifecycle._deadline, deadline)
        self.assertEqual(calls, ['stop'])

    def test_shared_budget_is_not_reset_for_each_facility(self):
        release = threading.Event()
        policy = lifecycle_mod.LifecyclePolicy(shutdown_timeout=.6, stage_timeout=.3,
                                               exit_reserve=.1)
        lifecycle = lifecycle_mod.Lifecycle(policy=policy)
        for name in ('web', 'jobs', 'driver', 'bus'):
            facility = lifecycle_mod._Service(lifecycle)
            facility.name = name
            facility._stop = lambda: release.wait(2)
            facility.start()
            lifecycle._start_order.append(facility)
        started = time.monotonic()
        with patch('hm.driver.runtime.player.emergency_stop'):
            lifecycle.stop()
            elapsed = time.monotonic() - started
            release.set()
            for facility in lifecycle._start_order:
                self.assertTrue(facility.stopped.wait(1))
        lifecycle._watchdog_cancel.set()
        self.assertLess(elapsed, .9)
        self.assertEqual(lifecycle.exit_code, 2)

    def test_bus_bind_failure_cleans_up_and_can_restart(self):
        import socket
        with socket.socket() as occupied:
            occupied.bind(('127.0.0.1', 0))
            occupied.listen()
            with config_overrides(DEFAULT__bus_ctrl_port=occupied.getsockname()[1]):
                bus = bus_mod.MessageBus()
                with self.assertRaises(bus_mod.BusError):
                    bus.start(bind_tcp=True)
                self.assertTrue(bus.stop())
        with config_overrides(DEFAULT__bus_ctrl_port=0):
            bus.start(bind_tcp=True)
            self.assertTrue(bus.stop())

    def test_bus_does_not_implicitly_restart_after_stop(self):
        bus = bus_mod.MessageBus()
        bus.start()
        bus.stop()
        self.assertFalse(bus.publish('late', {}))
        with self.assertRaises(bus_mod.BusError):
            bus.ensure_started()
        self.assertFalse(bus.running)

    def test_cancelled_async_job_is_not_reported_as_finished(self):
        from hm import jobs
        from hm.tasks.catalog import TaskSpec
        from hm.utils import store
        release = threading.Event()
        entered = threading.Event()
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(config_overrides(paths__profile_dir=str(root)))
        self.addCleanup(store.reset_connections)

        def blocked():
            entered.set()
            release.wait(3)

        store.ensure_task_schedule('blocked', 3600, time.time() - 1)
        runner = jobs.JobRunner()
        runner.register(TaskSpec(name='blocked', function=blocked, interval_seconds=3600))
        thread = threading.Thread(target=runner.run)
        thread.start()
        try:
            self.assertTrue(entered.wait(2))
            runner.stop()
            thread.join(.1)
            self.assertTrue(thread.is_alive())
            self.assertTrue(jobs.is_busy())
        finally:
            release.set()
            thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertFalse(jobs.is_busy())


if __name__ == "__main__":
    unittest.main()
