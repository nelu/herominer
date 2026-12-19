"""Shared game navigation operations."""
from ..driver.runtime import player as driver
from .state import game_state


def set_view(name):
    game_state.current_view = name


def set_menu_search(name="default"):
    return driver.set_run_inputs({'menu-check.txt': f"{name}"})


def back_views(count=1):
    return driver.to_clipboard(count).start(action="go-back")
