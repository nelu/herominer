"""Game actions gated by guild availability."""
from .. import actions as game_actions
from .menu import guild_menus


def play(file, go_back=False):
    return not guild_menus.is_disabled() and game_actions.play_action(file, go_back)


def check_complete(item, complete_macro, auto=True, day=True):
    return not guild_menus.is_disabled() and game_actions.check_complete(item, complete_macro, auto, day)


def if_daily_count(status_flag, action, count=1):
    return not guild_menus.is_disabled() and game_actions.if_daily_count(status_flag, action, count)
