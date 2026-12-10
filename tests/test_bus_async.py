import asyncio
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from hm import jobs, playback, settings
from hm.driver import DriverInterface
from hm.tasks import helper
from hm.utils import bus as bus_mod
from hm.utils import events, log as log_mod, service, session, store


def _child_worker_task(_queue, stop_event, timeout, value):
    child_log = log_mod.logger("hm.test_child")
    child_log.info("child-hello-zmq")
    return {"echo": value, "timeout": timeout}


class ZeroMQAsyncArchitectureTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.multiple(
            settings,
            PROFILE_DIR=self.root / "profile",
            STATE_DB_PATH=self.root / "profile" / "state.db",
            JOBS_DB_PATH=self.root / "profile" / "jobs.db",
            INPUT_HTTP_DIR=self.root / "runs",
            BUS_HOST="127.0.0.1",
            BUS_CTRL_PORT=0,
            BUS_PUB_PORT=0,
            BUS_LOG_PORT=0,
        ))
        store.reset_connections()
        events.reset_events()
        playback.reset()
        service.clear_shutdown()
        bus_mod.bus.reset_for_tests()
        jobs._periodic.clear()
        jobs._pending_once.clear()
        jobs._pending_periodic.clear()
        helper.CONFIG.clear()
        self.addCleanup(service.clear_shutdown)
        self.addCleanup(playback.reset)
        self.addCleanup(bus_mod.bus.reset_for_tests)
        self.addCleanup(store.reset_connections)

    def test_bus_pubsub_and_tcp_rpc(self):
        received = []
        done = threading.Event()

        def on_msg(topic, payload):
            received.append((topic, payload))
            done.set()

        bus_mod.bus.start(bind_tcp=True, write_endpoint_file=True)
        bus_mod.bus.subscribe("demo.", on_msg)
        bus_mod.bus.register_rpc("ping", lambda args: {"pong": args.get("v")})

        self.assertTrue(done_pub := bus_mod.bus.publish("demo.item", {"k": 42}))
        self.assertTrue(done.wait(2))
        self.assertEqual(received, [("demo.item", {"k": 42})])

        resp = bus_mod.send_control("ping", {"v": "ok"})
        self.assertEqual(resp, {"ok": True, "result": {"pong": "ok"}})
        self.assertTrue((self.root / "profile" / "bus.json").is_file())

    def test_zmq_log_streaming_without_sqlite_writes(self):
        from hm.web.websocket_server import SocketIOWebServer
        emitted = []
        done = threading.Event()
        server = SocketIOWebServer()

        def fake_emit(event, data):
            if event == "log":
                emitted.append(data["message"])
                if "zmq-live-log" in data["message"]:
                    done.set()

        server.socketio.emit = fake_emit
        bus_mod.bus.start(bind_tcp=False, write_endpoint_file=False)
        bus_mod.bus.subscribe("log.", server._on_bus_log)
        try:
            test_log = log_mod.logger("hm.tests.zmq_log")
            test_log.info("zmq-live-log")
            self.assertTrue(done.wait(2))
            self.assertTrue(any("zmq-live-log" in m for m in emitted))
            # Verify logs table in SQLite received zero writes
            self.assertEqual(store.max_log_id(), 0)
        finally:
            bus_mod.bus.unsubscribe("log.", server._on_bus_log)

    def test_events_sync_and_async_waiters_no_sqlite(self):
        def delayed_pub():
            time.sleep(0.02)
            events.publish_event("fast-signal", {"ok": True})

        t = threading.Thread(target=delayed_pub, daemon=True)
        t.start()
        t0 = time.monotonic()
        res = events.on_event("fast-signal", timeout=2)
        elapsed = time.monotonic() - t0
        self.assertEqual(res, {"ok": True})
        self.assertLess(elapsed, 0.5)
        t.join(timeout=1)

        async def run_async():
            fut_task = asyncio.create_task(events.async_on_event("async-signal", timeout=2))
            await asyncio.sleep(0.02)
            events.publish_event("async-signal", [123])
            return await fut_task

        self.assertEqual(asyncio.run(run_async(), loop_factory=bus_mod._make_loop), [123])
        self.assertEqual(store.max_event_id(), 0)

    def test_async_task_runner_executes_without_jobs_db(self):
        executed = []
        done = threading.Event()

        def run_fn():
            executed.append("ran")
            done.set()
            return True

        helper.set_task_config("mem_task", {"function": run_fn, "interval": "10 seconds"})
        store.ensure_task_schedule("mem_task", 10, next_run=time.time() - 1)
        jobs.register_periodic("mem_task", lambda now: store.reserve_due_task("mem_task", now.timestamp()), run_fn)

        runner = jobs.AsyncTaskRunner()
        thread = threading.Thread(target=runner.run, daemon=True)
        thread.start()
        try:
            self.assertTrue(done.wait(2))
            self.assertEqual(executed, ["ran"])
            self.assertFalse((self.root / "profile" / "jobs.db").exists())
        finally:
            runner.stop()
            thread.join(timeout=2)

    def test_playback_wait_for_completion_no_sqlite(self):
        token = playback.begin(10)
        playback.arm(token)
        claimed = playback.claim()
        self.assertEqual(claimed, token)

        def finish():
            time.sleep(0.02)
            playback.deliver(token, "end", "sig", lambda: (lambda: ("<ok/>", 7)), terminal=True)

        t = threading.Thread(target=finish, daemon=True)
        t.start()
        state, result_val = playback.wait_for_completion(token, timeout=2)
        t.join(timeout=1)
        self.assertEqual((state, result_val), ("finished", 7))
        self.assertFalse((self.root / "runs" / "playback.db").exists())
        playback.release(token)

    def test_shutdown_via_zmq_control_without_sqlite(self):
        bus_mod.bus.start(bind_tcp=True, write_endpoint_file=True)
        bus_mod.bus.register_rpc("shutdown", lambda _args: service.request_shutdown())
        self.assertFalse(service.check_shutdown())

        resp = bus_mod.send_control("shutdown")
        self.assertEqual(resp, {"ok": True, "result": True})
        with self.assertRaises(service.GracefulExit):
            service.check_shutdown()
        self.assertFalse(session.status().exists("game:stop"))

    def test_session_wait_for_entry_wakes_immediately(self):
        mgr = session.status("wait_test")

        def writer():
            time.sleep(0.02)
            mgr.set("ready", "yes")

        t = threading.Thread(target=writer, daemon=True)
        t.start()
        val = mgr.wait_for_entry("ready", timeout=2)
        t.join(timeout=1)
        self.assertEqual(val, "yes")

    def test_driver_do_request_over_zmq_pair(self):
        logged = []
        log_seen = threading.Event()

        def on_log(_topic, payload):
            logged.append(payload.get("message"))
            if payload.get("message") == "child-hello-zmq":
                log_seen.set()

        bus_mod.bus.start(bind_tcp=True, write_endpoint_file=False)
        bus_mod.bus.subscribe("log.", on_log)
        drv = DriverInterface()
        with patch("hm.driver.player", drv):
            resp = drv.do_request(_child_worker_task, 5, "payload-1")
            self.assertEqual(resp, {"data": {"echo": "payload-1", "timeout": 5}})
            worker = drv.selenium_worker
            again = drv.do_request(_child_worker_task, 5, 'payload-2')
            self.assertEqual(again['data']['echo'], 'payload-2')
            self.assertIs(drv.selenium_worker, worker)
            self.assertTrue(log_seen.wait(2))
            self.assertIn("child-hello-zmq", logged)
            drv._signal_worker_stop()
            drv.selenium_worker.join(timeout=5)
            drv.selenium_worker = None
            drv._close_worker_channel()


if __name__ == "__main__":
    unittest.main()
