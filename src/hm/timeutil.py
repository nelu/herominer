"""The application clock used by task scheduling and the dashboard."""
from datetime import datetime
from zoneinfo import ZoneInfo

from tzlocal import get_localzone

from .config.opts import CONF


def app_tz():
    return ZoneInfo(CONF.timezone) if CONF.timezone else get_localzone()


def app_now():
    return datetime.now(app_tz())


def app_from_timestamp(timestamp):
    return datetime.fromtimestamp(timestamp, app_tz())
