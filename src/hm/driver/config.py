from parse import search

from .. import settings
from ..utils import session

import copy
import json
import os
import threading

from ..utils import store
from ..utils.bus import bus
from ..utils.log import logger

log = logger(__name__)

_CONFIG_CACHE_LOCK = threading.RLock()
_CONFIG_CACHE: dict[tuple[str, str, str], dict] = {}


def _cache_key(store_key: str) -> tuple[str, str, str]:
    return (str(settings.STATE_DB_PATH), str(settings.APP_ACTIONS_CONFIG_DIR), store_key)


class JSONConfig(dict):
    """A dictionary-like class to handle reading and writing configuration files with SQLite fallback."""

    def __init__(self, file_name):
        super().__init__()
        self.file_path = os.path.join(settings.APP_ACTIONS_CONFIG_DIR, file_name)
        self.default_file_path = os.path.join(settings.PACKAGE_CONFIG_DIR, file_name)
        self.store = session.status("config_data")
        self.store_key = os.path.basename(file_name)
        self._load_config()

    def _load_config(self):
        """Load configuration from memory cache, SQLite store, or filesystem fallback."""
        ckey = _cache_key(self.store_key)
        with _CONFIG_CACHE_LOCK:
            cached = _CONFIG_CACHE.get(ckey)
            if cached is not None:
                self.update(copy.deepcopy(cached))
                return

        try:
            config_data = self.store.get(self.store_key)
            if config_data:
                self.update(config_data)
                with _CONFIG_CACHE_LOCK:
                    _CONFIG_CACHE[ckey] = copy.deepcopy(dict(self))
                return
        except (store.StoreError, OSError, ValueError, json.JSONDecodeError) as e:
            log.error(f"Warning: Failed to retrieve config from SQLite. Reason: {e}")

        # If SQLite retrieval fails, try loading from file
        source_path = self.file_path if os.path.exists(self.file_path) else self.default_file_path
        if os.path.exists(source_path):
            try:
                with open(source_path, "r", encoding="utf-8") as file:
                    if source_path.endswith(".json"):
                        self.update(json.load(file))  # Load JSON data
                        try:
                            self.store.set(self.store_key, self)
                        except (store.StoreError, OSError, ValueError):
                            pass
                    else:
                        self._load_text_file(file)  # Load non-JSON format
                with _CONFIG_CACHE_LOCK:
                    _CONFIG_CACHE[ckey] = copy.deepcopy(dict(self))
            except json.JSONDecodeError:
                print(f"Warning: {self.file_path} contains invalid JSON. Loading empty config.")
        else:
            log.info(f"File not found: {self.file_path}")
            # self.save()  # Create the file if it doesn't exist

    def _load_text_file(self, file):
        """Load configuration from a non-JSON file (store as raw text)."""
        self["content"] = file.read()  # Store entire content as a string

    def save(self, write_file=True):
        """Save the current config state to memory cache, file, and SQLite."""
        write_file and self.save_as(self.file_path)
        with _CONFIG_CACHE_LOCK:
            _CONFIG_CACHE[_cache_key(self.store_key)] = copy.deepcopy(dict(self))
        r = False
        try:
            r = self.store.set(self.store_key, self)
        except (store.StoreError, OSError, ValueError) as e:
            log.error(f"Warning: Failed to save config to SQLite. Reason: {e}")
        if bus.running:
            bus.publish("config.changed", {"name": self.store_key})

        return r

    def save_as(self, new_file_path):
        r = False
        """Save the current config state to a separate file."""
        os.makedirs(os.path.dirname(new_file_path), exist_ok=True)
        with open(new_file_path, "w", encoding="utf-8") as file:
            if new_file_path.endswith(".json"):
                r = json.dump(self, file, indent=4)
            else:
                r = file.write(self.get("content", ""))
        return r

    # Dictionary-like behavior
    def __getitem__(self, key):
        return super().get(key, None)  # Default to None if the key doesn't exist

    def __setitem__(self, key, value):
        super().__setitem__(key, value)
        self.save()  # Auto-save changes

    def __delitem__(self, key):
        if key in self:
            super().__delitem__(key)
            self.save()  # Auto-save after deletion

    def reset(self):
        """Reset the configuration file to an empty JSON object in both SQLite and filesystem."""
        self.clear()
        self.save()


def parse_coords(value):
    return isinstance(value, str) and search("{x:d}x{y:d}", value) or {}


def write_coords(coords, name="coords"):
    x_list = []
    y_list = []

    if isinstance(coords, str):
        coords = [coords]

    for xy in coords:
        coords = parse_coords(xy)  # Convert directly to integers
        if not coords:
            log.error(f"Invalid format: {xy}. Expected format 'NxM' (e.g., '222x111').")
            return False

        x_list.append(str(coords['x']))
        y_list.append(str(coords['y']))

    session.persist(f"{name}.x", "\n".join(x_list))
    session.persist(f"{name}.y", "\n".join(y_list))

    return True



