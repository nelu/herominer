"""Guild automation settings."""
from ...driver.config import JSONConfig


def config():
    return JSONConfig('guild.json')
