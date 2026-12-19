"""Process-local game and navigation state."""
from dataclasses import dataclass


@dataclass
class GameState:
    is_open: bool = False
    current_view: str | None = None
    city_screen_timestamp: float = 0


game_state = GameState()
