"""Automates Tower mode"""
from ...driver.config import JSONConfig
from ...driver.runtime import player as driver
from ..lifecycle import open_game
from ..runtime import game_stats
from ...utils.session import daily
from ...utils.log import logger
from .menu import menus
from .navigation import back_to_lobby, open_menu

log = logger(__name__)

DATA = daily()


def config():
    return JSONConfig('tower.json')

def set_level(level = None):

    if level is None:
        level = game_stats.get_data("towerGetInfo")
        level = level and level.get('floorNumber', 0)

    return DATA.set("tower-level", level)

def is_complete():
    return DATA.get_count("tower-level") >= 50 or DATA.is_complete("tower-battles")

def get_level():
    return game_stats.get_data("towerGetInfo")


def is_disabled():
    disabled = DATA.get("tower-disabled")
    match disabled:
        case "required":
            log.debug("run_tower: not available at current level. Skipping.")
        case "no-heroes":
            log.debug("run_tower: No heroes are available. Seems we lost all battles for today. Skipping.")
        case _:
            disabled = False

    return disabled


def collect_chests(count=1):
    r = []
    # Attempt to advance tower levels
    for i in range(1, count):
        log.info(f"play_battles: Attempting round {i}/{count}.")
        battle_result = driver.play_action("city/tower/play-battles")
        battle_result and DATA.increment("tower-level")
        r.append(battle_result)

        if is_complete() or is_disabled():
            log.debug("play_battles: Tower seems complete. Skipping next rounds.")
            break
    return r


def run_tower():
    """Executes the daily tower runs based on session conditions."""

    if is_disabled():
        log.warning("run_tower: Tower disabled. Skipping.")
        return False

    if (menus.open_menu_notification("tower")
            or (not is_complete() and open_menu("tower"))):
        log.info("run_tower: Collecting points and checking battles.")
        set_level()
        log.debug("Tower: Collecting points")
        open_game() and driver.play_action(f"city/tower/collect-points")
        if not (is_disabled() or is_complete()):
            log.debug("Tower: Collecting chests")
            collect_chests(config()['battles_per_run'])
        back_to_lobby()
    else:
        log.debug("run_tower: No tower notifications available. Skipping.")
