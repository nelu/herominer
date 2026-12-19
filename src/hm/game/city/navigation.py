"""City lobby navigation and screen cache."""
from datetime import datetime

from ...driver.runtime import player as driver
from ...utils import session
from ...utils.log import logger
from ..navigation import set_menu_search, set_view
from ..state import game_state

log = logger(__package__)


def is_on_main_screen():
    if not game_state.is_open:
        return False

    # Cache the value for five minutes.
    expired = (datetime.now().timestamp() - int(game_state.city_screen_timestamp)) > 300
    return not expired


def open_menu(name):
    """Open a city menu by name."""
    from ..lifecycle import open_game

    log.debug(f"open_menu: {name}")
    return open_game() and set_menu_search(name).start("city/open-city-menu")


def back_to_lobby():
    """Navigate back to the city lobby."""
    session.remove_entry("is_on_main_screen")
    r = driver.play_action(action="city/back-to-city", timeout=60)

    game_state.city_screen_timestamp = r and datetime.now().timestamp() or 0

    r and set_view("city")
    r or log.error("back_to_lobby: failed to return to the city screen")

    return game_state.city_screen_timestamp
