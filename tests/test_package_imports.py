"""Guard package boundaries in a fresh interpreter, without live automation."""
import ast
from pathlib import Path
import subprocess
import sys
from textwrap import dedent
import unittest


ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / 'src'


class PackageImportTests(unittest.TestCase):
    def run_probe(self, code):
        result = subprocess.run(
            [sys.executable, '-B', '-c', dedent(code)], cwd=ROOT,
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_initializers_contain_only_optional_docstrings(self):
        initializers = sorted((SRC / 'hm').rglob('__init__.py'))
        self.assertTrue(initializers)
        for path in initializers:
            with self.subTest(path=path.relative_to(ROOT)):
                tree = ast.parse(path.read_bytes(), filename=str(path))
                self.assertEqual(len(tree.body), int(ast.get_docstring(tree) is not None))

        packages = ['.'.join(path.parent.relative_to(SRC).parts) for path in initializers]
        self.run_probe(f"""
            from importlib import import_module
            import sys

            packages = {packages!r}
            for name in packages:
                import_module(name)
            loaded = {{name for name in sys.modules if name == 'hm' or name.startswith('hm.')}}
            assert loaded == set(packages), loaded - set(packages)
        """)

    def test_configuration_utilities_do_not_load_browser_or_driver(self):
        self.run_probe("""
            import sys
            from hm.driver.config import JSONConfig
            from hm.driver.exceptions import BrowserCommandError
            from hm.driver.processes import owned_process

            for name in ('hm.driver.runtime', 'hm.driver.interface', 'hm.driver.client',
                         'hm.driver.browser', 'seleniumwire', 'win32gui'):
                assert name not in sys.modules, name
        """)

    def test_worker_can_resolve_stats_without_creating_parent_services(self):
        self.run_probe("""
            import sys
            from threading import Event
            from hm.driver.worker import fetch_stats

            assert fetch_stats(None, Event(), max_retries=0) is None
            assert 'hm.game.stats' in sys.modules
            for name in ('hm.driver.runtime', 'hm.driver.client', 'hm.game.runtime'):
                assert name not in sys.modules, name
        """)

    def test_import_order_and_shared_instance_identity(self):
        orders = (
            ('hm.game.city.navigation', 'hm.game.lifecycle', 'hm.game.guild.menu',
             'hm.web.websocket_server', 'hm.driver.worker'),
            ('hm.cli', 'hm.web.websocket_server', 'hm.game.guild.menu',
             'hm.driver.worker', 'hm.game.city.navigation', 'hm.game.lifecycle'),
        )
        for order in orders:
            with self.subTest(order=order):
                self.run_probe(f"""
                    from importlib import import_module

                    for name in {order!r}:
                        import_module(name)
                    from hm.driver.runtime import player
                    from hm.driver.control import player as dashboard_driver
                    from hm.game.actions import driver as action_driver
                    from hm.game.lifecycle import game_stats as lifecycle_stats
                    from hm.game.runtime import game_stats
                    from hm.game.city.actions import menus as action_menus
                    from hm.game.city.menu import menus
                    assert player is dashboard_driver is action_driver
                    assert game_stats is lifecycle_stats
                    assert menus is action_menus
                """)
