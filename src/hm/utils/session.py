import json
import os
import threading
import time
from datetime import datetime
from pytimeparse import parse

from . import store as storage
from ..config.opts import CONF
from .log import logger
log = logger(__name__)

_entry_cond = threading.Condition()


def notify_entry(session_key: str, flag_name: str | None = None) -> None:
    with _entry_cond:
        _entry_cond.notify_all()


def has_session(what):
    return storage.exists(what)


def has_valid_flag(name):
    value = read_session(name)

    return value and int(value) > 0


def remove_entry(name):
    return storage.delete_value(name)


def persist_path(name, directory=None):
    if directory is None:
        directory = CONF.paths.cache_dir
    return os.path.normpath(os.path.join(directory, name))


def persist(name, data, directory=None):
    path = persist_path(name, directory)
    to_write = isinstance(data, str) and (data or "\n") or data
    with open(path, "w") as file:
        r = file.write(str(to_write))

    r or log.error(f"fail to write: {path}")
    return r


# $1 filename
# $2 reference variable
def read_session(name):
    return storage.get_value(name)


def read_session_mtime(name):
    return int(time.time() - storage.ttl(name))


def remove_file(file, directory=None):
    """Removes the file if it exists."""
    directory = CONF.paths.cache_dir if directory is None else directory
    path = os.path.join(directory, file)

    return file and os.path.exists(path) and os.remove(path)  # Delete file


# $1 filename
# $2 data
def write(name, value, ttl=None):
    return storage.set_value(name, value, ttl)


class BaseSessionManager:
    """
    Manages session flags using SQLite hashes.
    Each day's session is stored under a unique key with a custom prefix.
    """

    def __init__(self, prefix, storage=storage):
        self.prefix = prefix
        self.storage = storage

    @classmethod
    def entry(cls, prefix, storage=storage):
        return cls(prefix, storage)

    def count(self) -> int:
        session_key = self._get_session_key()
        return self.storage.hlen(session_key)

    def _get_session_key(self):
        return f"{self.prefix}"

    def set(self, flag_name=None, value=None, mapping=None):
        session_key = self._get_session_key()

        if mapping:
            res = self.storage.hset(session_key, mapping=mapping)
            notify_entry(session_key)
            return res

        flag_data = value if value is not None else datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        res = self.storage.hset(session_key, flag_name, flag_data)
        notify_entry(session_key, flag_name)
        return res

    def is_complete(self, name):
        return self.exists(f"completed_{name}")

    def get_count(self, name):
        r = self.get(name)
        if r:
            if isinstance(r, str):
                if r.isdigit():
                    r = int(r)
                else:
                    r = 0
        else:
            r = 0

        return r

    def increment(self, flag_name, amount=1):
        session_key = self._get_session_key()
        return self.storage.increment(session_key, flag_name, amount)

    def mark_complete(self, name):
        return self.set(f"completed_{name}")

    def get(self, flag_name):
        session_key = self._get_session_key()
        value = self.storage.hget(session_key, flag_name)

        return json.loads(value) if value else None

    def exists(self, flag_name):
        session_key = self._get_session_key()
        return self.storage.hexists(session_key, flag_name)

    def wait_for_entry(self, name, timeout=1000):
        deadline = time.monotonic() + timeout if timeout is not None else None
        with _entry_cond:
            while not self.exists(name):
                if deadline is not None:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        return None
                    _entry_cond.wait(timeout=min(remaining, 1.0))
                else:
                    _entry_cond.wait(timeout=1.0)

        return self.get(name)

    def get_all(self):
        session_key = self._get_session_key()
        flags = self.storage.hgetall(session_key)
        return {key: json.loads(value) for key, value in flags.items()}

    def remove(self, flag_name):
        session_key = self._get_session_key()
        return self.storage.hdel(session_key, flag_name)

    def clear_all(self):
        session_key = self._get_session_key()
        return self.storage.delete_hash(session_key)


class DailySessionManager(BaseSessionManager):
    """Session manager for daily tasks using SQLite hashes."""

    def set(self, flag_name=None, value=None, mapping=None):
        r = super().set(flag_name, value, mapping)
        session_key = self._get_session_key()

        # Ensure the hash expires in 48 hours
        self.storage.expire(session_key, parse("48 hours"))

        return r

    def _get_session_key(self):
        today = datetime.now().strftime("%Y-%m-%d")
        return f"{self.prefix}:{today}"


def status(entry="status"):
    return BaseSessionManager.entry(entry)


def daily(entry="status"):
    return DailySessionManager.entry(entry)
