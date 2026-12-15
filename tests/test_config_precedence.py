"""Configuration precedence and logging tests for the oslo.config surface."""
import logging
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from oslo_config import cfg

from hm.config import opts
from hm.config.runtime import ConfigRestartRequired, config_manager
from hm.utils import log as log_mod


class PrecedenceTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.conf = cfg.ConfigOpts()
        opts.register_options(self.conf)

    def test_env_overrides_default_and_cli_overrides_env(self):
        with patch.dict(os.environ, {'HM_DATA_DIR': str(self.root / 'env')}, clear=True):
            opts.load_config({}, conf=self.conf)
            self.assertEqual(opts._get(self.conf, opts.PATHS, 'data_dir'), str(self.root / 'env'))
            self.assertEqual(Path(opts._get(self.conf, opts.PATHS, 'profile_dir')),
                             self.root / 'env' / 'profile')
            self.assertEqual(Path(opts._get(self.conf, opts.PATHS, 'config_dir')),
                             self.root / 'env' / 'config')

            opts.load_config({'data_dir': str(self.root / 'cli')}, conf=self.conf)
            self.assertEqual(opts._get(self.conf, opts.PATHS, 'data_dir'), str(self.root / 'cli'))

    def test_dotenv_is_lower_precedence_than_process_environment(self):
        (self.root / '.env').write_text('HM_DATA_DIR=from-dotenv\nHM_SHARE_DIR=dotenv-share\n',
                                       encoding='utf-8')
        with patch.object(opts.paths, 'get_app_dir', return_value=self.root), \
                patch.dict(os.environ, {'HM_DATA_DIR': 'from-process'}, clear=True):
            opts.load_config({}, conf=self.conf)
            self.assertEqual(opts._get(self.conf, opts.PATHS, 'data_dir'), 'from-process')
            self.assertEqual(opts._get(self.conf, opts.PATHS, 'share_dir'), 'dotenv-share')

    def test_profile_change_drives_store_path_in_one_process(self):
        from hm.config.opts import CONF
        from hm.utils import store

        opts.register_options(CONF)

        old = CONF.paths.profile_dir
        self.addCleanup(lambda: CONF.set_override('profile_dir', old, group='paths'))
        self.addCleanup(store.reset_connections)

        CONF.set_override('profile_dir', str(self.root / 'a'), group='paths')
        store.reset_connections()
        self.assertEqual(store._path(), self.root / 'a' / 'state.db')
        CONF.set_override('profile_dir', str(self.root / 'b'), group='paths')
        store.reset_connections()
        self.assertEqual(store._path(), self.root / 'b' / 'state.db')

    def test_verbosity_maps_to_levels(self):
        expected = {0: logging.NOTSET, 1: logging.DEBUG, 2: logging.INFO,
                    3: logging.WARNING, 4: logging.ERROR}
        self.assertEqual(log_mod.VERBOSITY_LEVELS, expected)

    def test_runtime_update_changes_conf_and_notifies(self):
        config_manager.reset_for_tests()
        old = opts.CONF.game.url
        self.addCleanup(lambda: opts.CONF.set_override('url', old, group='game'))
        seen = []

        def callback(**kwargs):
            seen.append(kwargs)

        config_manager.subscribe(callback)
        self.addCleanup(config_manager.unsubscribe, callback)

        payload = config_manager.update('game', 'url', 'https://example.test/')

        self.assertEqual(opts.CONF.game.url, 'https://example.test/')
        self.assertEqual(payload['revision'], 1)
        self.assertEqual(seen[-1]['revision'], 1)
        self.assertEqual(seen[-1]['changes'][0],
                         {'group': 'game', 'name': 'url', 'value': 'https://example.test/'})

    def test_runtime_update_rejects_app_restart(self):
        old = opts.CONF.paths.data_dir
        with self.assertRaises(ConfigRestartRequired) as raised:
            config_manager.update('paths', 'data_dir', str(self.root / 'moved'))
        self.assertEqual(raised.exception.scope, 'app')
        self.assertEqual(opts.CONF.paths.data_dir, old)

    def test_verbosity_update_changes_managed_logger(self):
        old = opts.CONF.logging.verbosity
        self.addCleanup(log_mod._apply_verbosity)
        self.addCleanup(lambda: opts.CONF.set_override('verbosity', old, group='logging'))
        managed = log_mod.logger('hm.tests.runtime-verbosity')

        config_manager.update('logging', 'verbosity', 4)

        self.assertEqual(managed.level, logging.ERROR)


if __name__ == '__main__':
    unittest.main()
