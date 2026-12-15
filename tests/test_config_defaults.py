import json
import os
import runpy
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from hm.config import paths
from hm.config.runtime import ConfigChange, config_manager
from hm.driver.config import JSONConfig
from tests.config_helpers import config_overrides


class ConfigDefaultsTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.overrides = root / 'config'
        self.enterContext(config_overrides(paths__config_dir=str(self.overrides),
                                           paths__profile_dir=str(root)))

    def test_loads_default_and_saves_to_writable_config(self):
        name = 'game.json'
        default = paths.DEFAULT_CONFIG_DIR / name
        original = default.read_bytes()
        config = JSONConfig(name)
        self.assertEqual(config, json.loads(original))
        writable = self.overrides / name
        self.assertEqual(writable.read_bytes(), original)

        config['test_setting'] = 'updated'
        self.assertEqual(json.loads(writable.read_text(encoding='utf-8')), config)
        self.assertEqual(default.read_bytes(), original)

    def test_writable_file_takes_precedence_over_default(self):
        self.overrides.mkdir()
        (self.overrides / 'game.json').write_text('{"source": "file"}', encoding='utf-8')
        self.assertEqual(JSONConfig('game.json'), {'source': 'file'})
        self.assertEqual(json.loads((self.overrides / 'game.json').read_text(encoding='utf-8')),
                         {'source': 'file'})

    def test_loads_text_default_and_seeds_writable_copy(self):
        name = 'heroes-grow-list'
        original = (paths.DEFAULT_CONFIG_DIR / name).read_text(encoding='utf-8')
        self.assertEqual(JSONConfig(name)['content'], original)
        self.assertEqual((self.overrides / name).read_text(encoding='utf-8'), original)
        self.assertEqual((paths.DEFAULT_CONFIG_DIR / name).read_text(encoding='utf-8'), original)

    def test_seeds_every_default_file_byte_identical(self):
        defaults = sorted(path for path in paths.DEFAULT_CONFIG_DIR.iterdir() if path.is_file())
        for path in defaults:
            with self.subTest(name=path.name):
                JSONConfig(path.name)
        for path in defaults:
            with self.subTest(name=path.name):
                self.assertEqual((self.overrides / path.name).read_bytes(), path.read_bytes())

    def test_config_changed_invalidates_cached_json_config(self):
        name = 'game.json'
        JSONConfig(name)  # populate the process cache

        self.overrides.mkdir(exist_ok=True)
        external = {'source': 'external-writer'}
        (self.overrides / name).write_text(json.dumps(external), encoding='utf-8')
        config_manager.announce([ConfigChange('json', name, None)], source='test')

        self.assertEqual(JSONConfig(name), external)


class ConfigPathTest(unittest.TestCase):
    def test_onefile_defaults_resolve_from_bundle_and_writes_go_beside_exe(self):
        with TemporaryDirectory() as temp_dir:
            executable_dir = Path(temp_dir).resolve()
            with patch.dict(os.environ, {'LOCALAPPDATA': temp_dir}, clear=True):
                compiled = runpy.run_path(paths.__file__, init_globals={
                    '__compiled__': SimpleNamespace(containing_dir=str(executable_dir)),
                })

        self.assertEqual(compiled['DEFAULT_CONFIG_DIR'], Path(paths.__file__).resolve().parents[1] / '_defaults')
        self.assertEqual(compiled['get_app_dir'](), executable_dir)


if __name__ == '__main__':
    unittest.main()
