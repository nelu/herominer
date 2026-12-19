"""Resolve shipped scheduler targets without executing any automation."""
from importlib import import_module
from inspect import signature
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from hm.tasks.catalog import component_specs
from hm.utils.service import parse_call_function
from tests.config_helpers import config_overrides


class TaskResolutionTests(unittest.TestCase):
    def assert_target_accepts(self, path, args):
        resolved = parse_call_function(f'hm.{path}')
        owner = import_module(resolved['package'])
        if resolved['classname']:
            owner = getattr(owner, resolved['classname'])
        target = getattr(owner, resolved['method'])
        self.assertTrue(callable(target), path)
        signature(target).bind(*args)

    def test_all_default_tasks_and_conditions_resolve(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        with config_overrides(paths__config_dir=str(root / 'config'),
                              paths__profile_dir=str(root / 'profile')):
            specs = component_specs()
            self.assertEqual(len(specs), 38)
            self.assertEqual(len({spec.name for spec in specs}), len(specs))
            for spec in specs:
                with self.subTest(task=spec.name, target=spec.function):
                    self.assert_target_accepts(spec.function, spec.args)
                for tag in spec.tags:
                    if tag.startswith('if:'):
                        with self.subTest(task=spec.name, tag=tag):
                            self.assert_target_accepts(tag.removeprefix('if:'), ())

        city_task = next(spec for spec in specs if spec.name == 'game.city.check_menus')
        self.assertEqual(city_task.function, 'game.city.actions.check_menus')
