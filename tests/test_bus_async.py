import asyncio
import multiprocessing
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from hm import jobs, playback
from hm.config.opts import CONF, snapshot
from hm.config.runtime import config_manager
from hm.driver.exceptions import BrowserCommandError
from hm.driver.interface import DriverInterface
from hm.tasks import helper
from hm.utils import bus as bus_mod
from hm.utils import events, log as log_mod, service, session, store
from tests.config_helpers import config_overrides


def _config_subscriber(pub_ep, values, revision, ready, result):
    """Spawned process: subscribe to the bus and report the applied hot config."""
    import json

    import zmq

    from hm.config.opts import apply_snapshot
    from hm.config.runtime import config_manager

    apply_snapshot(values)
    config_manager.prime(revision)
    ctx = zmq.Context(io_threads=1)
    sub = ctx.socket(zmq.SUB)
    sub.setsockopt(zmq.LINGER, 0)
    sub.connect(pub_ep)
    sub.setsockopt_string(zmq.SUBSCRIBE, 'config.changed')
    ready.set()
    try:
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            if not sub.poll(100):
                continue
            frames = sub.recv_multipart()
            payload = json.loads(frames[1].decode('utf-8'))
            if config_manager.apply_event(payload):
                result.send((config_manager.revision, config_manager.hot_changes()))
                return
        result.send(None)
    finally:
        sub.close(linger=0)
        ctx.term()


class ZeroMQAsyncArchitectureTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(config_overrides(
            paths__profile_dir=str(self.root / "profile"),
            paths__input_http_dir=str(self.root / "runs"),
            DEFAULT__bus_host="127.0.0.1",
            DEFAULT__bus_ctrl_port=0,
            DEFAULT__bus_pub_port=0,
            DEFAULT__bus_log_port=0,
        ))
        store.reset_connections()
        events.reset_events()
        playback.reset()
        service.clear_shutdown()
        bus_mod.bus.reset_for_tests()
        jobs.set_runner(None)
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
        from hm.tasks.catalog import TaskSpec

        executed = []
        done = threading.Event()

        def run_fn():
            executed.append("ran")
            done.set()
            return True

        store.ensure_task_schedule("mem_task", 10, next_run=time.time() - 1)
        runner = jobs.JobRunner()
        runner.register(TaskSpec(name="mem_task", function=run_fn, interval_seconds=10))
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

    def test_config_changed_reaches_child_process(self):
        bus_mod.bus.start(bind_tcp=True, write_endpoint_file=False)
        pub_ep = bus_mod.bus.endpoints['pub']
        self.assertTrue(pub_ep)

        config_manager.reset_for_tests()
        old = CONF.game.url
        self.addCleanup(lambda: CONF.set_override('url', old, group='game'))

        ctx = multiprocessing.get_context('spawn')
        ready = ctx.Event()
        reader, writer = ctx.Pipe(duplex=False)
        child = ctx.Process(
            target=_config_subscriber,
            args=(pub_ep, snapshot(), config_manager.revision, ready, writer),
        )
        child.start()
        writer.close()
        self.addCleanup(child.join, 5)
        self.addCleanup(child.terminate)
        self.addCleanup(reader.close)

        self.assertTrue(ready.wait(10), 'child config subscriber did not start')
        time.sleep(.3)  # let the SUB connection complete before publishing
        payload = config_manager.update('game', 'url', 'https://child.example/')

        self.assertTrue(reader.poll(10), 'child did not receive config.changed')
        applied = reader.recv()
        self.assertIsNotNone(applied)
        revision, hot = applied
        self.assertEqual(revision, payload['revision'])
        self.assertIn({'group': 'game', 'name': 'url', 'value': 'https://child.example/'}, hot)

    def test_worker_control_syncs_hot_config_over_pipe(self):
        config_manager.reset_for_tests()
        old = CONF.game.url
        self.addCleanup(lambda: CONF.set_override('url', old, group='game'))
        client = DriverInterface()
        self.addCleanup(config_manager.unsubscribe, client._on_config_change)
        client._worker_revision = 0
        config_manager.update('game', 'url', 'https://pipe.example/')
        channel = Mock()

        client._handle_worker_control({'type': 'config_ready', 'revision': 0}, channel)

        message = channel.send.call_args.args[0]
        self.assertEqual(message['type'], 'config_update')
        self.assertIn({'group': 'game', 'name': 'url', 'value': 'https://pipe.example/'},
                      message['payload']['hot'])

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

    def test_named_worker_commands_recover_after_error_and_publish_logs(self):
        logged = []
        log_seen = threading.Event()

        def on_log(_topic, payload):
            logged.append(payload.get("message"))
            if payload.get("message") == "Browser command failed: missing":
                log_seen.set()

        bus_mod.bus.start(bind_tcp=True, write_endpoint_file=False)
        bus_mod.bus.subscribe("log.", on_log)
        drv = DriverInterface()
        self.addCleanup(drv.stop_chromium)
        with self.assertRaisesRegex(BrowserCommandError, 'missing'):
            drv.request('missing', timeout=20)
        worker = drv.selenium_worker
        self.assertIsNone(drv.request('fetch_stats', timeout=10, max_retries=0))
        self.assertIs(drv.selenium_worker, worker)
        self.assertTrue(log_seen.wait(2))

    def test_stats_retry_exhaustion_stops_worker_and_respawns_on_next_request(self):
        # A missing explicit driver fails before a real browser can start.
        self.enterContext(config_overrides(browser__chromedriver=str(self.root / 'missing.exe')))
        drv = DriverInterface()
        self.addCleanup(config_manager.unsubscribe, drv._on_config_change)
        self.addCleanup(drv.stop_chromium)
        self.assertIsNone(drv.request('fetch_stats', timeout=20, max_retries=0))
        worker = drv.selenium_worker

        # Verify recovery without touching any real, manually opened windows.
        browser = Mock(pid=1234)
        orphaned_driver = Mock(pid=1235)
        with patch('hm.driver.client.browser_processes', return_value=[browser]) as scan, \
             patch('hm.driver.client.terminate_processes') as terminate, \
             patch('hm.driver.client.psutil.Process') as process:
            process.return_value.ppid.return_value = os.getpid()
            process.return_value.children.return_value = [orphaned_driver]
            with self.assertRaisesRegex(BrowserCommandError, 'after 2 attempts'):
                drv.request('fetch_stats', timeout=20, max_retries=2)
        scan.assert_called_once_with(CONF.browser.binary)
        terminate.assert_called_once_with({browser, orphaned_driver})
        self.assertFalse(worker.is_alive())
        self.assertIsNone(drv.selenium_worker)

        self.assertIsNone(drv.request('fetch_stats', timeout=20, max_retries=0))
        self.assertIsNot(drv.selenium_worker, worker)
        self.assertTrue(drv.selenium_worker.is_alive())


if __name__ == "__main__":
    unittest.main()
