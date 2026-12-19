"""Exercise the shared state and call ordering without a browser or recorder."""
import unittest
from unittest.mock import Mock, call, patch

from hm.driver import control
from hm.game import actions, lifecycle
from hm.game.city import navigation
from hm.game.guild import actions as guild_actions
from hm.game.state import game_state


class GameLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.multiple(game_state, is_open=False, current_view=None,
                                        city_screen_timestamp=0))
        self.clock = self.enterContext(patch.object(navigation, 'datetime'))
        self.clock.now.return_value.timestamp.return_value = 1_000
        self.remove_entry = self.enterContext(patch.object(navigation.session, 'remove_entry'))
        self.calls = Mock()
        self.driver = self.calls.driver
        self.stats = self.calls.stats
        self.enterContext(patch.object(lifecycle, 'driver', self.driver))
        self.enterContext(patch.object(navigation, 'driver', self.driver))
        self.enterContext(patch.object(lifecycle, 'game_stats', self.stats))
        self.enterContext(patch.object(lifecycle, 'log'))
        self.enterContext(patch.object(navigation, 'log'))

    def test_open_when_city_is_cached_skips_automation(self):
        game_state.is_open = True
        game_state.city_screen_timestamp = 700
        self.driver.check_process_and_window.return_value = True
        self.assertTrue(lifecycle.open_game())
        self.assertEqual(self.calls.mock_calls, [call.driver.check_process_and_window()])
        game_state.city_screen_timestamp = 699
        self.assertFalse(navigation.is_on_main_screen())
        self.assertTrue(lifecycle.open_game())  # An open browser still counts as open.
        self.driver.start.assert_not_called()
        self.remove_entry.assert_not_called()

    def test_opens_closed_game_in_order_and_updates_shared_navigation_state(self):
        self.assertTrue(lifecycle.open_game())
        self.assertEqual(self.calls.mock_calls, [
            call.stats.update_stats(), call.driver.start(action='main-screen'),
            call.driver.play_action(action='city/back-to-lobby', timeout=60),
        ])
        self.remove_entry.assert_called_once_with('is_on_main_screen')
        self.assertTrue(game_state.is_open)
        self.assertEqual(game_state.city_screen_timestamp, 1_000)
        self.assertEqual(game_state.current_view, 'city')

    def test_open_short_circuits_each_failed_step(self):
        attempts = [call.stats.update_stats(), call.driver.start(action='main-screen'),
                    call.driver.play_action(action='city/back-to-lobby', timeout=60)]
        for failure in range(len(attempts)):
            with self.subTest(failed_step=failure):
                self.calls.reset_mock()
                for i, method in enumerate((self.stats.update_stats, self.driver.start,
                                            self.driver.play_action)):
                    method.return_value = i != failure
                self.assertFalse(lifecycle.open_game())
                self.assertEqual(self.calls.mock_calls, attempts[:failure + 1])
                self.assertFalse(game_state.is_open)
                self.assertEqual(game_state.city_screen_timestamp, 0)
                self.assertIsNone(game_state.current_view)

    def test_stale_session_is_closed_before_opening_a_new_one(self):
        game_state.is_open = True
        self.driver.check_process_and_window.return_value = False
        self.assertTrue(lifecycle.open_game())
        self.assertEqual(self.calls.mock_calls, [
            call.driver.check_process_and_window(), call.driver.check_process_and_window(),
            call.stats.reset_stats(), call.driver.stop(), call.stats.update_stats(),
            call.driver.start(action='main-screen'),
            call.driver.play_action(action='city/back-to-lobby', timeout=60),
        ])

    def test_dashboard_stop_invalidates_the_same_session_without_stopping_recorder(self):
        game_state.is_open = True
        game_state.city_screen_timestamp = 1_000
        game_state.current_view = 'city'
        with patch.object(control, 'player', self.driver):
            control.DriverControl().execute('chromium', 'stop', 'expected-process')
        self.assertEqual(self.calls.mock_calls, [
            call.driver.stop_chromium(expected='expected-process'), call.stats.reset_stats(),
        ])
        self.assertFalse(game_state.is_open)
        self.assertFalse(navigation.is_on_main_screen())
        self.assertEqual(game_state.city_screen_timestamp, 0)
        self.assertEqual(game_state.current_view, 'city')


class GameActionTests(unittest.TestCase):
    def test_go_back_even_if_opening_the_game_fails(self):
        with patch.object(actions, 'open_game', return_value=False), \
             patch.object(actions, 'driver') as driver, \
             patch.object(actions, 'back_to_lobby') as back:
            self.assertFalse(actions.play_action('city/menu-tower', go_back=True))
        driver.start.assert_not_called()
        back.assert_called_once_with()

    def test_daily_completion_does_not_replay_a_finished_macro(self):
        session = Mock()
        session.is_complete.return_value = True
        with patch.object(actions.session, 'daily', return_value=session), \
             patch.object(actions, 'play_action') as play:
            self.assertTrue(actions.check_complete('tower', 'tower/fight'))
        play.assert_not_called()
        session.mark_complete.assert_not_called()

    def test_guild_disabled_prevents_game_actions(self):
        with patch.object(guild_actions.guild_menus, 'is_disabled', return_value=True), \
             patch.object(actions, 'play_action') as play:
            self.assertFalse(guild_actions.play('guild/menu-war'))
        play.assert_not_called()
