"""General game settings."""
from ..driver.config import JSONConfig


def config():
    return JSONConfig('game.json')
