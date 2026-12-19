"""Open, invalidate and close the game session."""
from ..driver.runtime import player as driver
from ..utils.log import logger
from .city.navigation import back_to_lobby, is_on_main_screen
from .runtime import game_stats
from .state import game_state

log = logger(__package__)


def game_is_open():
    return game_state.is_open and driver.check_process_and_window()


def open_game():
    """Open the game in the browser."""
    if game_is_open() and is_on_main_screen():
        return True
    elif not game_is_open():
        if game_state.is_open:
            log.error(f"not game_is_opened: Game found in invalid state {game_state.is_open} - GAME_IS_OPEN")
            close_game()

        game_state.is_open = bool(game_stats.update_stats()
                                  and driver.start(action="main-screen")
                                  and back_to_lobby())
        game_state.is_open or log.error('open_game: failed to open the city screen')
    else:
        log.debug('open_game: already open')

    return game_state.is_open


def invalidate_session():
    game_state.city_screen_timestamp = 0
    game_state.is_open = False
    game_stats.reset_stats()


def close_game():
    invalidate_session()
    driver.stop()
