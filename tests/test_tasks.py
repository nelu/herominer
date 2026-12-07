import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from hm import jobs, settings
from hm.tasks import helper
from hm.utils import store


class TasksTestCase(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.multiple(
            settings,
            PROFILE_DIR=self.root / 'profile',
            STATE_DB_PATH=self.root / 'profile' / 'state.db',
            JOBS_DB_PATH=self.root / 'profile' / 'jobs.db',
        ))
        store.reset_connections()
        jobs._huey = None
        jobs._periodic.clear()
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

    def test_schedule_registers_periodic_task(self):
        helper.schedule_task("test_periodic", {
            "function": "game.game_is_open",
            "interval": "1 hour",
        })
        self.assertIn("test_periodic", helper.CONFIG)
        self.assertIn("test_periodic", jobs._periodic)
        self.assertIsNotNone(store.get_task_schedule("test_periodic"))


if __name__ == '__main__':
    unittest.main()
