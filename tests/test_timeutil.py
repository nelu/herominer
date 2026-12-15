import os
from datetime import datetime, timedelta, timezone
from unittest import TestCase
from unittest.mock import patch
from zoneinfo import ZoneInfo

from oslo_config import cfg

from hm import timeutil
from hm.config import opts
from tests.config_helpers import config_overrides


class ApplicationTimeTests(TestCase):
    def test_explicit_zone_converts_epochs_using_seasonal_offsets(self):
        with config_overrides(DEFAULT__timezone='America/New_York'):
            winter = timeutil.app_from_timestamp(datetime(2026, 1, 1, tzinfo=timezone.utc).timestamp())
            summer = timeutil.app_from_timestamp(datetime(2026, 7, 1, tzinfo=timezone.utc).timestamp())
            self.assertEqual(winter.utcoffset(), timedelta(hours=-5))
            self.assertEqual(summer.utcoffset(), timedelta(hours=-4))
            self.assertEqual(timeutil.app_now().tzinfo, ZoneInfo('America/New_York'))

    def test_empty_setting_uses_discovered_zone(self):
        with config_overrides(DEFAULT__timezone=''), patch.object(timeutil, 'get_localzone', return_value=ZoneInfo('Asia/Tokyo')):
            self.assertEqual(timeutil.app_tz(), ZoneInfo('Asia/Tokyo'))

    def test_load_config_rejects_an_unknown_zone(self):
        with patch.dict(os.environ, {'HM_TIMEZONE': 'Invalid/Timezone'}), patch.object(opts, 'load_dotenv'):
            with self.assertRaisesRegex(ValueError, 'Invalid HM_TIMEZONE .* use an IANA name'):
                opts.load_config(conf=cfg.ConfigOpts())
