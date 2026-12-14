import json
import unittest
from unittest.mock import patch

from hm.config import paths
from hm.driver import collector
from hm.game import chat, social


class SocialConfigFileTest(unittest.TestCase):
    def setUp(self):
        path = paths.DEFAULT_CONFIG_DIR / 'social.json'
        self.config = json.loads(path.read_text(encoding='utf-8'))

    def test_packaged_defaults(self):
        self.assertTrue(self.config['page_url'].startswith('https://'))
        for key in ('step_ratio', 'settle_ms', 'idle_rounds',
                    'max_steps', 'max_distance_px', 'deadline_ms'):
            self.assertIn(key, self.config['collector']['scroll'])
        self.assertIn('game.social.check_bonus_links', self.config['tasks'])
        self.assertIn('game.chat.announce_bonus_links', self.config['tasks'])
        self.assertIn('announce_chat_msg', self.config['templates'])
        self.assertEqual(self.config['collector']['link_selector'], 'a[href]')
        self.assertIn('bit.ly', self.config['collector']['link_hosts'])
        self.assertIn('herowars.me', self.config['collector']['link_hosts'])


class CollectorMigrationTest(unittest.TestCase):
    def test_migrates_legacy_collector_once(self):
        conf = {'collector': {
            'link_hosts': ['bit.ly'],
            'link_selector': social.LEGACY_LINK_SELECTOR,
            'scroll': {'max_steps': 5},
        }}
        self.assertTrue(social._migrate_collector(conf))
        self.assertEqual(conf['collector']['link_hosts'], ['bit.ly', 'herowars.me'])
        self.assertEqual(conf['collector']['link_selector'], 'a[href]')
        self.assertEqual(conf['collector']['scroll'], {'max_steps': 5})
        self.assertFalse(social._migrate_collector(conf))

    def test_empty_hosts_get_both_defaults(self):
        conf = {'collector': {'link_hosts': []}}
        self.assertTrue(social._migrate_collector(conf))
        self.assertEqual(conf['collector']['link_hosts'], ['bit.ly', 'herowars.me'])


class CollectorOptionsTest(unittest.TestCase):
    def test_defaults_and_overrides(self):
        options = collector._merge_options({
            'post_selector': 'div.post',
            'scroll': {'max_steps': 3},
        })
        self.assertEqual(options['post_selector'], 'div.post')
        self.assertEqual(options['scroll']['max_steps'], 3)
        self.assertEqual(options['scroll']['idle_rounds'],
                         collector.DEFAULT_COLLECTOR['scroll']['idle_rounds'])
        self.assertEqual(options['link_hosts'], collector.DEFAULT_COLLECTOR['link_hosts'])


class CheckBonusLinksConfigTest(unittest.TestCase):
    def test_forwards_page_url_and_collector_config(self):
        conf = {'page_url': 'https://example.test/feed',
                'collector': {'scroll': {'max_steps': 4, 'deadline_ms': 60000}}}
        with patch.object(social, 'config', return_value=conf), \
                patch.object(social.driver, 'request', return_value=['https://bit.ly/x']) as request, \
                patch.object(social.driver, 'stop_chromium'), \
                patch.object(social, 'close_game'), \
                patch.object(social, 'get_valid_bonus_links', return_value=None), \
                patch.object(social, 'open_latest_links', return_value=0), \
                patch.object(social.session, 'persist'):
            social.check_bonus_links()

        args, kwargs = request.call_args
        self.assertEqual(args[0], 'collect_bonus_links')
        self.assertEqual(kwargs['url'], 'https://example.test/feed')
        self.assertEqual(kwargs['config']['scroll']['max_steps'], 4)
        # navigation (30s) + scroll deadline (60s) + margin
        self.assertGreaterEqual(kwargs['timeout'], 90)


class ChatTemplateConfigTest(unittest.TestCase):
    def test_announce_uses_social_template(self):
        conf = {'templates': {'announce_chat_msg': 'Links: {{ links | join(" ") }}'}}
        with patch.object(social, 'config', return_value=conf), \
                patch.object(social, 'get_valid_bonus_links',
                             return_value=['https://bit.ly/x']), \
                patch.object(social, 'delete_valid_bonus_links'), \
                patch.object(chat, 'send_chat_msg') as send:
            chat.announce_bonus_links()

        send.assert_called_once_with('Links: https://bit.ly/x')


if __name__ == '__main__':
    unittest.main()
