"""Hero automation settings."""
from ...driver.config import JSONConfig


def config():
    return JSONConfig('heroes.json')
