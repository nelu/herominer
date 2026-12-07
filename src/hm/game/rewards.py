"""Handles collecting daily and event rewards with session tracking"""

from ..utils.session import write, read_session


def collect_daily_rewards():
    """Simulates collecting daily login rewards and stores in session state"""
    write("rewards:daily", "collected")
    print("Daily rewards collected.")

def check_daily_rewards():
    """Checks if daily rewards have been collected from session state"""
    return read_session("rewards:daily")



