import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from hm import result, settings
from hm.utils import events, store


class EventsStoreTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.multiple(
            settings,
            PROFILE_DIR=self.root / 'profile',
            STATE_DB_PATH=self.root / 'profile' / 'state.db',
            JOBS_DB_PATH=self.root / 'profile' / 'jobs.db',
        ))
        store.reset_connections()
        events.EVENT_HANDLERS.clear()
        events._cursor = None
        self.addCleanup(store.reset_connections)

    def test_event_round_trip(self):
        received = []
        events.one_time_handler('test-event', lambda value: received.append(value))
        event_id = events.publish_event('test-event', ['x'])
        self.assertGreater(event_id, 0)
        events.run_handle_events()
        self.assertEqual(received, ['x'])

    def test_result_action_publishes(self):
        received = []
        events.one_time_handler(result.PLAY_RESULT, lambda value: received.append(value))
        events.register_event(result.PLAY_RESULT, lambda value: received.append(value))
        result.action('0')
        events.run_handle_events()
        self.assertEqual(received, [0, 0])


if __name__ == '__main__':
    unittest.main()
