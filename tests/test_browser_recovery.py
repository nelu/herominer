import threading
import unittest
from unittest.mock import Mock, patch

import psutil

from hm.driver.processes import browser_processes, terminate_processes
from hm.game.stats import fetch_stats_with_retries


class BrowserRecoveryTests(unittest.TestCase):
    def test_termination_targets_the_configured_executable_and_escalates(self):
        binary = r'C:\Brave\brave.exe'
        main = Mock(pid=100, info={'name': 'BRAVE.EXE'})
        main.exe.return_value = binary.upper()
        child = Mock(pid=101, info={'name': 'brave.exe'})
        child.exe.return_value = binary
        other_install = Mock(pid=102, info={'name': 'brave.exe'})
        other_install.exe.return_value = r'C:\Portable\brave.exe'
        exited = Mock(pid=103, info={'name': 'brave.exe'})
        exited.exe.side_effect = psutil.NoSuchProcess(exited.pid)
        with patch('hm.driver.processes.psutil.process_iter', return_value=[main, child, other_install, exited]), \
             patch('hm.driver.processes.psutil.wait_procs', side_effect=[([main], [child]), ([child], [])]):
            terminate_processes(list(browser_processes(binary)))

        main.terminate.assert_called_once()
        main.kill.assert_not_called()
        child.terminate.assert_called_once()
        child.kill.assert_called_once()
        other_install.terminate.assert_not_called()
        exited.terminate.assert_not_called()

    def test_stop_during_final_attempt_does_not_trigger_recovery(self):
        stop = threading.Event()

        def interrupted(*args, **kwargs):
            stop.set()
            return False

        with patch('hm.game.stats.fetch_stats', side_effect=interrupted):
            self.assertIsNone(fetch_stats_with_retries(Mock(), stop, max_retries=1))

    def test_success_after_retry_returns_stats(self):
        stats = [{'ident': 'heroGetAll'}]
        with patch('hm.game.stats.fetch_stats', side_effect=[False, stats]) as fetch:
            self.assertIs(fetch_stats_with_retries(Mock(), threading.Event(), max_retries=3), stats)
        self.assertEqual(fetch.call_count, 2)
