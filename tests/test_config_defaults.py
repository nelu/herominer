import json
import os
import runpy
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from hm import settings
from hm.driver.config import JSONConfig
from hm.utils import session, store


class ConfigDefaultsTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.overrides = root / 'config'
        self.enterContext(patch.multiple(settings, APP_ACTIONS_CONFIG_DIR=str(self.overrides),
                                         STATE_DB_PATH=root / 'state.db'))
        self.addCleanup(store.reset_connections)

    def test_loads_default_and_saves_to_writable_config(self):
        name = 'game.json'
        default = settings.DEFAULT_CONFIG_DIR / name
        original = default.read_bytes()
        config = JSONConfig(name)
        self.assertEqual(config, json.loads(original))
        writable = self.overrides / name
        self.assertFalse(writable.exists())

        config['test_setting'] = 'updated'
        self.assertEqual(json.loads(writable.read_text(encoding='utf-8')), config)
        self.assertEqual(default.read_bytes(), original)

    def test_writable_file_takes_precedence_over_default(self):
        self.overrides.mkdir()
        (self.overrides / 'game.json').write_text('{"source": "file"}', encoding='utf-8')
        self.assertEqual(JSONConfig('game.json'), {'source': 'file'})

    def test_sqlite_takes_precedence_over_writable_file(self):
        self.overrides.mkdir()
        (self.overrides / 'game.json').write_text('{"source": "file"}', encoding='utf-8')
        session.status('config_data').set('game.json', {'source': 'sqlite'})
        self.assertEqual(JSONConfig('game.json'), {'source': 'sqlite'})

    def test_loads_text_default_without_creating_a_writable_copy(self):
        name = 'heroes-grow-list'
        original = (settings.DEFAULT_CONFIG_DIR / name).read_text(encoding='utf-8')
        self.assertEqual(JSONConfig(name)['content'], original)
        self.assertFalse((self.overrides / name).exists())


class ConfigPathTest(unittest.TestCase):
    def test_onefile_defaults_resolve_from_bundle_and_writes_go_beside_exe(self):
        with TemporaryDirectory() as temp_dir:
            executable_dir = Path(temp_dir).resolve()
            with patch.dict(os.environ, {'LOCALAPPDATA': temp_dir}, clear=True), \
                    patch('dotenv.load_dotenv'):
                compiled = runpy.run_path(settings.__file__, init_globals={
                    '__compiled__': SimpleNamespace(containing_dir=str(executable_dir)),
                })

        self.assertEqual(compiled['DEFAULT_CONFIG_DIR'], Path(settings.__file__).resolve().parent / '_defaults')
        self.assertEqual(Path(compiled['APP_ACTIONS_CONFIG_DIR']), executable_dir / 'config')
