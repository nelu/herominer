"""City menu notification processing and scheduled checks."""
from ...utils.log import logger
from ..actions import play_action
from .menu import menus
from .settings import config

log = logger(__package__)


def run_if_notification(name, back=True):
    o = menus.has_menu_notification(name) and play_action(f"city/menu-{name}", back)
    o or log.warning(f"run_if_notification: failed {name}")
    return o


def process_menu(menu_name):
    log.debug(f"process_menu: {menu_name}")
    r = run_if_notification(menu_name)
    r and menus.screen_data.remove(menu_name)
    return r


def check_menus():
    """Run the configured city menus and count successful actions."""
    i = 0
    for menu_name in config()['active_menus']:
        if process_menu(menu_name):
            i += 1
    return i
