"""Guild menu navigation and availability."""
from ...driver.runtime import player as driver
from ...utils.log import logger
from ...utils.session import daily
from ..city.menu import Menus
from ..city.navigation import back_to_lobby
from ..lifecycle import open_game
from ..navigation import set_menu_search
from .settings import config

log = logger(__package__)


class GuildMenus(Menus):
    def __init__(self):
        super().__init__("guild")

    @staticmethod
    def config():
        return config()

    @staticmethod
    def back_to_menu():
        return driver.start("guild/back-to-menu")

    def open_menu(self, name="default"):
        log.debug(f"open_menu: {name}")
        r = (open_game() and set_menu_search(name).start("guild/menu-open"))
        return r

    def process_menu(self, menu_name):
        log.debug(f"process_menu: {menu_name}")
        o = self.open_menu(menu_name) and driver.start(f"guild/menu-{menu_name}")
        back_to_lobby()
        return o

    @staticmethod
    def is_disabled():
        return daily().exists("guild-disabled")


guild_menus = GuildMenus()
