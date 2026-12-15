from parse import search

from ..config import paths
from ..config.opts import CONF
from ..config.runtime import JSON_GROUP, ConfigChange, config_manager
from ..utils import session

import copy
import json
import ntpath
import os
import tempfile
import threading
from pathlib import Path

from ..utils.log import logger

log = logger(__name__)

_CONFIG_CACHE_LOCK = threading.RLock()
_CONFIG_CACHE: dict[tuple[str, str], dict] = {}


def invalidate_config_cache(name: str | None = None) -> None:
    """Drop cached JSON configuration, for one key or for every key."""
    with _CONFIG_CACHE_LOCK:
        if name is None:
            _CONFIG_CACHE.clear()
            return
        for key in [key for key in _CONFIG_CACHE if key[1] == name]:
            _CONFIG_CACHE.pop(key, None)


def _on_config_change(*, changes=(), **_kwargs) -> None:
    for change in changes:
        if change.get('group') == JSON_GROUP:
            invalidate_config_cache(change.get('name'))


config_manager.subscribe(_on_config_change)


def _cache_key(store_key: str) -> tuple[str, str]:
    return (str(CONF.paths.config_dir), store_key)


class ConfigNameError(ValueError):
    """A configuration file name is invalid or escapes the writable directory."""


_INVALID_NAME_CHARS = frozenset('<>:"|?*')


def config_file(name: str) -> Path:
    """Resolve a plain configuration file name inside the writable directory.

    Directory separators, drives, reserved Windows names and characters, and
    names whose resolved path leaves the configuration directory are rejected.
    """
    if not isinstance(name, str) or not name.strip():
        raise ConfigNameError('A configuration name is required')
    if name in ('.', '..') or name != name.rstrip(' .'):
        raise ConfigNameError(f'Invalid configuration name: {name!r}')
    if ntpath.basename(name) != name or ntpath.splitdrive(name)[0]:
        raise ConfigNameError(f'Configuration names cannot contain a path: {name!r}')
    if ntpath.isabs(name) or ntpath.isreserved(name):
        raise ConfigNameError(f'Invalid configuration name: {name!r}')
    if any(character in _INVALID_NAME_CHARS or ord(character) < 32 for character in name):
        raise ConfigNameError(f'Invalid configuration name: {name!r}')
    base = Path(CONF.paths.config_dir).resolve()
    path = (base / name).resolve()
    if path.parent != base:
        raise ConfigNameError(f'Configuration name escapes the config directory: {name!r}')
    return path


def resolve_config_name(name: str) -> str:
    """Return ``name`` when it is visible as-is, else the ``.json`` variant."""
    if name.endswith('.json'):
        return name
    if config_file(name).exists() or (Path(paths.DEFAULT_CONFIG_DIR) / name).is_file():
        return name
    return f'{name}.json'


def config_names() -> list[str]:
    """Return every configuration file visible to the application."""
    names: set[str] = set()
    for base in (Path(paths.DEFAULT_CONFIG_DIR), Path(CONF.paths.config_dir)):
        if base.is_dir():
            names.update(path.name for path in base.iterdir() if path.is_file())
    return sorted(names)


def _seed_working_copy(source: Path, target: Path) -> None:
    """Install a bundled default into the writable directory without clobbering."""
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_path = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as file:
            file.write(source.read_bytes())
            file.flush()
            os.fsync(file.fileno())
        try:
            os.link(temp_path, target)
        except FileExistsError:
            pass
        except OSError:
            if not target.exists():
                os.replace(temp_path, target)
    finally:
        try:
            os.unlink(temp_path)
        except FileNotFoundError:
            pass


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_path = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            file.write(text)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temp_path, path)
    finally:
        try:
            os.unlink(temp_path)
        except FileNotFoundError:
            pass


class JSONConfig(dict):
    """Dictionary-like configuration backed by component JSON files.

    The writable file is authoritative. Bundled defaults are used only when no
    writable file exists.
    """

    def __init__(self, file_name):
        super().__init__()
        self.file_path = config_file(file_name)
        self.default_file_path = os.path.join(paths.DEFAULT_CONFIG_DIR, os.path.basename(file_name))
        self.store_key = os.path.basename(file_name)
        self._load_config()

    def _ensure_working_copy(self) -> None:
        """Seed the writable file from the bundled default on first load."""
        if os.path.exists(self.file_path):
            return
        default_path = Path(self.default_file_path)
        if not default_path.is_file():
            return
        with _CONFIG_CACHE_LOCK:
            if not os.path.exists(self.file_path):
                _seed_working_copy(default_path, Path(self.file_path))

    def _load_config(self):
        ckey = _cache_key(self.store_key)
        with _CONFIG_CACHE_LOCK:
            cached = _CONFIG_CACHE.get(ckey)
            if cached is not None:
                self.update(copy.deepcopy(cached))
                return

        self._ensure_working_copy()

        source_path = None
        if os.path.exists(self.file_path):
            source_path = self.file_path
        elif os.path.exists(self.default_file_path):
            source_path = self.default_file_path

        if source_path:
            try:
                with open(source_path, "r", encoding="utf-8") as file:
                    if str(source_path).endswith(".json"):
                        self.update(json.load(file))
                    else:
                        self._load_text_file(file)
            except json.JSONDecodeError:
                log.warning(f"Warning: {source_path} contains invalid JSON. Loading empty config.")
                self.clear()
        else:
            log.info(f"File not found: {self.file_path}")

        with _CONFIG_CACHE_LOCK:
            _CONFIG_CACHE[ckey] = copy.deepcopy(dict(self))

    def _load_text_file(self, file):
        """Load configuration from a non-JSON file (store as raw text)."""
        self.update(content=file.read())

    def save(self, write_file=True):
        """Save the current config to the writable file and notify listeners."""
        r = False
        if write_file:
            r = self.save_as(self.file_path)
        with _CONFIG_CACHE_LOCK:
            _CONFIG_CACHE[_cache_key(self.store_key)] = copy.deepcopy(dict(self))
        config_manager.announce(
            [ConfigChange(JSON_GROUP, self.store_key, None)],
            source='json-config',
        )

        return r

    def save_as(self, new_file_path):
        """Atomically save the current config state to ``new_file_path``."""
        new_file_path = Path(new_file_path)
        if str(new_file_path).endswith(".json"):
            text = json.dumps(dict(self), indent=4) + "\n"
        else:
            text = self.get("content", "")
        _atomic_write(Path(new_file_path), text)
        return True

    def delete_file(self) -> bool:
        """Remove the writable override so the bundled default applies again."""
        try:
            os.unlink(self.file_path)
        except FileNotFoundError:
            return False
        invalidate_config_cache(self.store_key)
        config_manager.announce(
            [ConfigChange(JSON_GROUP, self.store_key, None)],
            source='json-config',
        )
        return True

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
        """Reset the writable configuration file to an empty JSON object."""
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
