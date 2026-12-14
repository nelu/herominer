import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from hm.utils import session, store
from tests.config_helpers import config_overrides


class SessionStoreTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(config_overrides(paths__profile_dir=str(self.root / 'profile')))
        store.reset_connections()
        self.addCleanup(store.reset_connections)

    def test_session_write_exists_and_mtime(self):
        self.assertFalse(session.has_session('end-value'))
        session.write('end-value', 1)
        self.assertTrue(session.has_session('end-value'))
        self.assertEqual(int(session.read_session('end-value')), 1)
        self.assertLessEqual(abs(time.time() - session.read_session_mtime('end-value')), 2)

    def test_daily_hash_expiry(self):
        from datetime import datetime
        session.daily().set('tower-level', 3)
        key = f"status:{datetime.now().strftime('%Y-%m-%d')}"
        self.assertGreater(store.hash_ttl(key), 48 * 60 * 60 - 5)
        self.assertEqual(session.daily().get('tower-level'), 3)


if __name__ == '__main__':
    unittest.main()
