"""General game actions and daily completion checks."""
from ..driver.runtime import player as driver
from ..utils import session
from ..utils.log import logger
from .city.navigation import back_to_lobby
from .lifecycle import open_game

log = logger(__package__)

def perform_action(action_name):
    """Simulates performing an in-game action"""
    print(f"Performing action: {action_name}")


def play_action(file, go_back=False):
    r = open_game() and driver.start(file)
    go_back and back_to_lobby()
    return r


def if_daily_count(status_flag, action, count=1):
    return session.daily().get_count(status_flag) < count and play_action(action, False)


def if_daily_action(status_flag, action):
    return not session.daily().get(status_flag) and play_action(action, False)


def check_complete(item, complete_macro, auto=True, daily=True):
    """Run the completion macro if the item is not already complete."""
    sess = daily and session.daily() or session.status()
    if not sess.is_complete(item):
        r = play_action(complete_macro, False)
        log.debug(f"check_complete: {item} completing with {complete_macro} - result: {r}")
        auto and r and sess.mark_complete(item)
    else:
        r = True
        log.debug(f"check_complete: {item} already completed")
    return r
