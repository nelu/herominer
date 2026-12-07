"""Handles buying, selling, and upgrading items with session tracking"""

from ..utils.session import read_session, write

def buy_item(item_name, price):
    """Purchases an item from the shop and updates session balance"""
    current_gold = read_session("player:gold") or 0
    if current_gold >= price:
        write("player:gold", current_gold - price)
        print(f"Bought {item_name} for {price} gold.")
    else:
        print(f"Not enough gold to buy {item_name}.")

def get_gold_balance():
    """Retrieves player's gold balance from session state"""
    return read_session("player:gold")



