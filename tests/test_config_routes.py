import json
import tempfile
import unittest
from pathlib import Path

from hm import jobs
from hm.config.opts import CONF
from hm.driver.config import ConfigNameError, JSONConfig, config_file
from hm.tasks import helper
from hm.utils import store
from tests.config_helpers import config_overrides


class ConfigFileTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.config_dir = root / 'config'
        self.enterContext(config_overrides(paths__config_dir=str(self.config_dir),
                                           paths__profile_dir=str(root / 'profile')))
        self.addCleanup(store.reset_connections)

    def test_rejects_names_outside_the_config_directory(self):
        for name in ('', '.', '..', '../escape.json', '..\\escape.json',
                     'C:\\escape.json', 'C:escape.json', 'foo/bar.json',
                     'CON', 'CON.json', 'game.json:stream', 'game.json ',
                     'reserved<.json', '\x01.json'):
            with self.subTest(name=name):
                with self.assertRaises(ConfigNameError):
                    config_file(name)
        self.assertFalse((Path(CONF.paths.config_dir).parent / 'escape.json').exists())

    def test_accepts_plain_names(self):
        path = config_file('game.json')
        self.assertEqual(path.parent, Path(CONF.paths.config_dir).resolve())
        self.assertEqual(path.name, 'game.json')


class ConfigRouteTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(config_overrides(
            paths__config_dir=str(root / 'config'),
            paths__profile_dir=str(root / 'profile'),
        ))
        store.reset_connections()
        jobs.set_runner(None)
        helper.CONFIG.clear()
        self.addCleanup(store.reset_connections)
        from hm.web import WebServer
        self.client = WebServer().app.test_client()

    @property
    def config_dir(self):
        return Path(CONF.paths.config_dir)

    def write(self, name, data):
        self.config_dir.mkdir(parents=True, exist_ok=True)
        path = self.config_dir / name
        path.write_text(json.dumps(data), encoding='utf-8')
        return path

    def test_route_rejects_drive_and_reserved_names(self):
        for url in ('C%3A%5Cescape.json', 'CON.json', 'game.json%3Astream',
                    'reserved%3C.json'):
            with self.subTest(url=url):
                response = self.client.get(f'/configuration/{url}')
                self.assertEqual(response.status_code, 400, response.get_json())

    def test_create_rejects_invalid_name(self):
        response = self.client.post('/configuration/',
                                    json={'name': 'C:\\escape.json', 'content': {}})
        self.assertEqual(response.status_code, 400, response.get_json())
        self.assertFalse((self.config_dir.parent / 'escape.json').exists())

    def test_update_rejects_invalid_task_fields_before_writing(self):
        original = {'tasks': {'demo': {'function': 'game.demo', 'interval': '1 hour'}}}
        path = self.write('game.json', original)
        for bad in (
            {'tasks': {'demo': {'function': 'game.demo', 'interval': 'not-a-duration'}}},
            {'tasks': {'demo': {'function': 'game.demo', 'at': 'not-a-time'}}},
            {'tasks': {'demo': {'function': 42, 'interval': 60}}},
            {'tasks': {'demo': {'function': 'game.demo', 'args': 'nope'}}},
            {'tasks': []},
        ):
            with self.subTest(bad=bad):
                response = self.client.put('/configuration/game.json', json=bad)
                self.assertEqual(response.status_code, 400, response.get_json())
                self.assertEqual(json.loads(path.read_text(encoding='utf-8')), original)

    def test_valid_update_is_written(self):
        data = {'tasks': {'demo': {'function': 'game.demo', 'interval': '5 minutes'}}}
        response = self.client.put('/configuration/game.json', json=data)
        self.assertEqual(response.status_code, 200, response.get_json())
        self.assertEqual(JSONConfig('game.json'), data)

    def test_default_catalog_configs_pass_validation(self):
        from hm.config import paths
        from hm.tasks.catalog import validate_config
        for path in Path(paths.DEFAULT_CONFIG_DIR).glob('*.json'):
            if path.name == 'api_response.json':
                continue
            with self.subTest(name=path.name):
                validate_config(path.name, json.loads(path.read_text(encoding='utf-8')))


if __name__ == '__main__':
    unittest.main()
