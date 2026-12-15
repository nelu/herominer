from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from pathlib import Path
from subprocess import TimeoutExpired
from unittest import TestCase
from unittest.mock import Mock, patch

import hm
import psutil
from hm.web import system_status
from tests.config_helpers import config_overrides


class SystemStatusTests(TestCase):
    def test_snapshot_uses_host_timezone_and_package_volume(self):
        now = datetime(2026, 12, 15, 10, 30, tzinfo=timezone(timedelta(hours=5, minutes=30), 'IST'))
        data_dir = str(Path('custom data') / 'game')
        with config_overrides(DEFAULT__timezone='America/New_York', paths__data_dir=data_dir), \
             patch.object(system_status, 'datetime', Mock(now=Mock(return_value=Mock(astimezone=Mock(return_value=now))))), \
             patch.object(psutil, 'boot_time', return_value=now.timestamp() - 3661), \
             patch.object(psutil, 'cpu_count', return_value=8), \
             patch.object(psutil, 'virtual_memory', return_value=Mock(percent=37.5, total=16 * 2 ** 30)) as memory, \
             patch.object(psutil, 'disk_usage', return_value=Mock(used=10, total=100, percent=10)) as disk:
            data = system_status.system_snapshot(cpu=0.0, resources={'memory': 433 * 2 ** 20, 'cpu': 3.2})

        package = str(Path(hm.__file__).resolve().parent)
        disk.assert_called_once_with(package)
        memory.assert_called_once_with()
        self.assertEqual(data, dict(time='2026-12-15T10:30:00+05:30', timezone='IST', cpu=0.0, cpu_count=8,
                                    app_time='2026-12-15T00:00:00-05:00', app_timezone='America/New_York',
                                    app_timezone_configured=True,
                                    memory=37.5, memory_total=16 * 2 ** 30,
                                    disk=dict(used=10, total=100, percent=10), gpu=None,
                                    uptime=3661, directory=package, data_directory=data_dir,
                                    resources={'memory': 433 * 2 ** 20, 'cpu': 3.2}))

    def test_unavailable_metrics_do_not_hide_other_data(self):
        with patch.object(psutil, 'disk_usage', side_effect=OSError), \
             patch.object(psutil, 'virtual_memory', side_effect=psutil.AccessDenied), \
             patch.object(psutil, 'boot_time', side_effect=NotImplementedError):
            data = system_status.system_snapshot()
        for field in ('disk', 'memory', 'memory_total', 'uptime'):
            self.assertIsNone(data[field])
        self.assertIsNotNone(datetime.fromisoformat(data['time']).utcoffset())
        self.assertTrue(data['directory'])

    def test_gpu_probe_parses_multiple_adapters_and_unavailable_counters(self):
        output = 'NVIDIA GPU A, 0, 2048, 8192\nNVIDIA GPU B, [N/A], 40, 4096\n'
        with patch.object(system_status.subprocess, 'run', return_value=Mock(stdout=output)):
            self.assertEqual(system_status.nvidia_gpus(), [
                dict(name='NVIDIA GPU A', percent=0, used_mib=2048, total_mib=8192),
                dict(name='NVIDIA GPU B', percent=None, used_mib=40, total_mib=4096),
            ])

    def test_gpu_probe_is_optional(self):
        for error in (FileNotFoundError(), TimeoutExpired('nvidia-smi', 1)):
            with self.subTest(error=error), patch.object(system_status.subprocess, 'run', side_effect=error):
                self.assertIsNone(system_status.nvidia_gpus())

    def test_application_resources_sample_only_the_current_process(self):
        process = Mock(pid=42, create_time=Mock(return_value=100), oneshot=nullcontext,
                       cpu_times=Mock(side_effect=[Mock(user=i, system=1) for i in range(1, 4)]),
                       memory_info=Mock(side_effect=[Mock(rss=400), Mock(rss=500), psutil.AccessDenied(42)]))
        resources = system_status.ApplicationResources()
        with patch.object(psutil, 'Process', return_value=process) as lookup, \
             patch.object(psutil, 'cpu_count', return_value=4), \
             patch('hm.driver.control.time.monotonic', side_effect=[0, 4.99, 5, 10]):
            self.assertEqual(resources.snapshot(), {'memory': 400})
            self.assertEqual(resources.snapshot(), {'memory': 400})
            self.assertEqual(resources.snapshot(), {'memory': 500, 'cpu': 5.0})
            self.assertEqual(resources.snapshot(), {})
        self.assertEqual([call.args for call in lookup.call_args_list], [(), (42,), (42,), (42,)])
        process.children.assert_not_called()
