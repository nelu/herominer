import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

from hm import jobs
from hm.tasks import helper
from hm.tasks.catalog import TaskSpec, component_specs, next_at_run, next_window_open, within_window
from tests.config_helpers import config_overrides
from hm.utils import store


class TasksTestCase(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(config_overrides(
            paths__profile_dir=str(self.root / 'profile'),
            paths__config_dir=str(self.root / 'config'),
        ))
        store.reset_connections()
        jobs.set_runner(None)
        helper.CONFIG.clear()
        self.addCleanup(store.reset_connections)

    def test_execute_task(self):
        calls = []
        helper.set_task_config("test_execute_tasks", {
            "function": lambda *args: calls.append(args),
            "interval": "1 second",
            "args": ["8"],
        })
        store.ensure_task_schedule("test_execute_tasks", 1)
        helper.execute_task("test_execute_tasks")
        self.assertEqual(calls, [("8",)])
        self.assertEqual(helper.get_last_run_status("test_execute_tasks"), None)

    def test_parse_tags(self):
        with patch.object(helper, 'run_package', return_value=True) as fn:
            self.assertIs(helper.parse_tag_actions(["if:game.player.PlayerStats.has_gold"]), True)
            fn.assert_called_once_with({'function': 'game.player.PlayerStats.has_gold'}, helper.log, False)

    def test_time_window(self):
        self.assertFalse(helper.within_window({"before": "00:00:00"}))
        self.assertFalse(helper.within_window({"after": "23:59:59"}))

    def test_task_window_uses_application_time(self):
        with config_overrides(DEFAULT__timezone='America/New_York'):
            task = {'after': '09:00:00', 'before': '10:00:00'}
            before = datetime(2026, 3, 8, 12, 59, tzinfo=timezone.utc)
            opening = datetime(2026, 3, 8, 13, tzinfo=timezone.utc)
            self.assertFalse(within_window(task, before))
            self.assertEqual(next_window_open(task, before), opening)
            self.assertTrue(within_window(task, opening))

    def test_daily_job_reserves_next_local_run_across_dst(self):
        with config_overrides(DEFAULT__timezone='America/New_York'):
            zone = ZoneInfo('America/New_York')
            runner = jobs.JobRunner()
            self.assertEqual(runner._scheduler.timezone, zone)
            spec = TaskSpec(name='daily', function=lambda: True, at='09:00:00', interval_seconds=86400)
            first = datetime(2026, 3, 7, 9, tzinfo=zone)
            next_day = datetime(2026, 3, 8, 9, tzinfo=zone)
            with patch('hm.tasks.catalog.app_now', return_value=first.replace(hour=8)):
                runner.register(spec)
            self.assertEqual(store.get_task_schedule(spec.name)['next_run'], first.timestamp())
            with patch('hm.jobs.app_now', return_value=first), patch.object(runner, '_execute') as execute:
                runner._dispatch(spec.name, runner._generations[spec.name], runner._scheduled[spec.name])
            execute.assert_called_once_with(spec)
            self.assertEqual(store.get_task_schedule(spec.name)['next_run'], next_day.timestamp())
            self.assertEqual(next_day.timestamp() - first.timestamp(), 23 * 3600)
            with patch('hm.tasks.helper.app_now', return_value=first), patch('hm.tasks.helper.run_package', return_value=True):
                self.assertTrue(helper.execute_spec(spec))
            with patch('hm.tasks.helper.app_now', return_value=next_day), patch('hm.tasks.helper.run_package', return_value=True):
                self.assertTrue(helper.execute_spec(spec))
                self.assertIsNone(helper.execute_spec(spec))

    def test_repeated_hour_does_not_schedule_a_second_daily_run(self):
        with config_overrides(DEFAULT__timezone='America/New_York'):
            zone = ZoneInfo('America/New_York')
            repeated = datetime(2026, 11, 1, 1, 15, tzinfo=zone, fold=1)
            following = datetime(2026, 11, 2, 1, 30, tzinfo=zone)
            self.assertEqual(next_at_run('01:30:00', repeated), following.timestamp())

    def test_schedule_registers_task(self):
        runner = jobs.JobRunner()
        jobs.set_runner(runner)
        self.addCleanup(jobs.set_runner, None)
        helper.schedule_task("test_periodic", {
            "function": "game.lifecycle.game_is_open",
            "interval": "1 hour",
        })
        self.assertIn("test_periodic", helper.CONFIG)
        self.assertIn("test_periodic", runner._specs)
        self.assertIsNotNone(store.get_task_schedule("test_periodic"))

    def test_component_catalog_baseline(self):
        specs = component_specs()
        self.assertEqual(len(specs), 38)
        names = {spec.name for spec in specs}
        self.assertIn("play_guild/guild-war", names)
        self.assertIn("city_shop.buy_items-town", names)
        social = [spec for spec in specs if spec.name == "game.social.check_bonus_links"]
        self.assertEqual([spec.source for spec in social], ["social.json"])
        shop = next(spec for spec in specs if spec.name == "city_shop.buy_items-town")
        self.assertEqual(shop.function, "game.shop.buy_items")
        self.assertEqual(shop.args, ("town",))
        helper.set_catalog(specs)
        self.assertEqual(len(helper.get_configured_tasks()), 38)

    def test_execute_spec_uses_spec_fields(self):
        calls = []
        spec = TaskSpec(name="spec_task", function=lambda value: calls.append(value),
                        args=("ok",), interval_seconds=60)
        store.ensure_task_schedule("spec_task", 60)
        helper.execute_spec(spec)
        self.assertEqual(calls, ["ok"])

    def test_stale_callback_cannot_claim_replaced_registration(self):
        runner = jobs.JobRunner()
        calls = []
        runner.register(TaskSpec(name="fenced", function=lambda: calls.append('old'),
                                 interval_seconds=60))
        generation = runner._generations["fenced"]
        job_id = runner._scheduled["fenced"]

        runner.remove("fenced")
        runner.register(TaskSpec(name="fenced", function=lambda: calls.append('new'),
                                 interval_seconds=60))
        current = runner._scheduled["fenced"]
        self.assertNotEqual(job_id, current)

        with patch.object(store, 'reserve_due_task') as reserve:
            runner._dispatch("fenced", generation, job_id)
        reserve.assert_not_called()
        self.assertEqual(calls, [])
        self.assertEqual(runner._scheduled["fenced"], current)

        runner.remove("fenced")
        runner._dispatch("fenced", runner._generations.get("fenced", generation), current)
        self.assertEqual(calls, [])

    def test_reconcile_removes_jobs_and_preserves_due_time(self):
        runner = jobs.JobRunner()
        jobs.set_runner(runner)
        self.addCleanup(jobs.set_runner, None)

        due = time.time() + 1000
        store.ensure_task_schedule("keep", 3600, next_run=due)
        store.ensure_task_schedule("drop", 3600, next_run=due)
        runner.reconcile([
            TaskSpec(name="keep", function="one", args=("a",), interval_seconds=3600),
            TaskSpec(name="drop", function="two", interval_seconds=3600),
        ])
        keep = store.get_task_schedule("keep")
        self.assertIsNotNone(keep)
        self.assertEqual(keep["next_run"], due)

        runner.reconcile([
            TaskSpec(name="keep", function="one", args=("b",), interval_seconds=3600),
        ])
        self.assertIsNone(store.get_task_schedule("drop"))
        keep = store.get_task_schedule("keep")
        self.assertIsNotNone(keep)
        self.assertEqual(keep["next_run"], due)


class TaskRoutesTestCase(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(config_overrides(
            paths__profile_dir=str(root / 'profile'),
            paths__config_dir=str(root / 'config'),
        ))
        store.reset_connections()
        jobs.set_runner(None)
        helper.CONFIG.clear()
        self.addCleanup(store.reset_connections)
        from hm.web.server import WebServer
        self.client = WebServer().app.test_client()

    def test_write_routes_are_disabled(self):
        self.assertEqual(self.client.post('/tasks/', json={"function": "x", "interval": "1 hour"}).status_code, 405)
        self.assertEqual(self.client.put('/tasks/foo', json={}).status_code, 405)
        self.assertEqual(self.client.delete('/tasks/foo').status_code, 405)

    def test_detail_route_accepts_slash_in_task_id(self):
        helper.set_task_config("play_guild/guild-war", {"function": "x", "interval": "1 hour"})
        response = self.client.get('/tasks/play_guild/guild-war')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["id"], "play_guild/guild-war")

    def test_list_returns_configured_catalog(self):
        helper.set_catalog(component_specs())
        response = self.client.get('/tasks/', headers={'Accept': 'application/json'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.get_json()), 38)

    def test_reload_drops_a_removed_shop_job(self):
        import json
        from hm.config import paths
        from hm.config.opts import CONF
        from hm.driver.config import invalidate_config_cache
        from hm.tasks import scheduler

        runner = jobs.JobRunner()
        jobs.set_runner(runner)
        scheduler._runner = runner
        self.addCleanup(jobs.set_runner, None)
        self.addCleanup(setattr, scheduler, '_runner', None)

        specs = component_specs()
        helper.set_catalog(specs)
        for spec in specs:
            runner.register(spec)
        self.assertIn("city_shop.buy_items-town", helper.get_configured_tasks())

        data = json.loads((paths.DEFAULT_CONFIG_DIR / 'shop.json').read_text(encoding='utf-8'))
        del data['city_shop']['town']
        config_dir = Path(CONF.paths.config_dir)
        config_dir.mkdir(parents=True, exist_ok=True)
        (config_dir / 'shop.json').write_text(json.dumps(data), encoding='utf-8')
        invalidate_config_cache('shop.json')

        scheduler._reload_catalog()

        self.assertNotIn("city_shop.buy_items-town", helper.get_configured_tasks())
        self.assertIsNone(store.get_task_schedule("city_shop.buy_items-town"))
        self.assertEqual(len(helper.get_configured_tasks()), 37)

        restarted = jobs.JobRunner()
        self.addCleanup(jobs.set_runner, None)
        restarted.reconcile(component_specs())
        self.assertNotIn("city_shop.buy_items-town", restarted._specs)
        self.assertIsNone(store.get_task_schedule("city_shop.buy_items-town"))


class TaskSnapshotTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(config_overrides(
            paths__profile_dir=str(root / 'profile'),
            paths__config_dir=str(root / 'config'),
        ))
        store.reset_connections()
        jobs.set_runner(None)
        helper.CONFIG.clear()
        self.addCleanup(store.reset_connections)
        from hm.web.websocket_server import SocketIOWebServer
        self.server = SocketIOWebServer()
        self.addCleanup(self.server.stop)
        self.runner = jobs.JobRunner()
        jobs.set_runner(self.runner)
        self.addCleanup(jobs.set_runner, None)

    def subscribe(self):
        client = self.server.socketio.test_client(self.server.app)
        self.addCleanup(lambda: client.is_connected() and client.disconnect())
        client.emit('tasks_subscribe')
        return client

    def wait_snapshot(self, client):
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            data = [p['args'][0] for p in client.get_received() if p['name'] == 'tasks_snapshot']
            if data:
                return data[-1]
            time.sleep(.01)
        self.fail('No tasks_snapshot broadcast')

    def test_removal_pushes_snapshot_to_every_client_and_detail_is_gone(self):
        specs = component_specs()
        self.runner.reconcile(specs)
        helper.set_catalog(specs)
        name = 'city_shop.buy_items-town'
        generation = self.runner._generations[name]
        job_id = self.runner._scheduled[name]
        first, second = self.subscribe(), self.subscribe()
        self.assertIn(name, self.wait_snapshot(first))
        self.assertIn(name, self.wait_snapshot(second))

        remaining = [spec for spec in specs if spec.name != name]
        self.runner.reconcile(remaining)
        helper.set_catalog(remaining)
        jobs.notify({'catalog': True})
        self.assertNotIn(name, self.wait_snapshot(first))
        self.assertNotIn(name, self.wait_snapshot(second))

        response = self.server.app.test_client().get(f'/tasks/{name}')
        self.assertEqual(response.status_code, 404)

        with patch.object(store, 'reserve_due_task') as reserve, \
             patch.object(self.runner, '_execute') as execute:
            self.runner._dispatch(name, generation, job_id)
        reserve.assert_not_called()
        execute.assert_not_called()

        reconnected = self.subscribe()
        snapshot = self.wait_snapshot(reconnected)
        self.assertNotIn(name, snapshot)
        self.assertEqual(len(snapshot), 37)


if __name__ == '__main__':
    unittest.main()
