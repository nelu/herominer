"""Handles Campaign mode automation"""
from ...driver.config import JSONConfig
from ...utils.log import logger
from ...utils.session import daily
from ..actions import perform_action

log = logger(__name__)

DATA = daily()


def config():
    return JSONConfig('campaign.json')


def start_campaign_mission(mission_id):
    """Starts a campaign mission"""
    perform_action(f"start-campaign-{mission_id}")
