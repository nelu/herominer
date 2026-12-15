"""Runtime configuration updates shared inside a process and across workers.

``oslo.config`` is a mutable, process-local registry.  This module serialises
multi-option updates, assigns a monotonic revision and fans the result out over
the local Blinker signal and the ZeroMQ bus.  Restart-required options are
classified here so callers cannot silently change a value that only takes
effect after a process or browser restart.
"""
from __future__ import annotations

from dataclasses import dataclass
import logging
import threading
from typing import Any, Callable, Iterable

from . import opts
from .signals import config_changed

log = logging.getLogger(__name__)

DEFAULT_GROUP = 'DEFAULT'
JSON_GROUP = 'json'

# Options every consumer can observe changing while it runs.
HOT_OPTIONS = frozenset({
    (DEFAULT_GROUP, 'resolution'),
    ('driver', 'path'),
    ('driver', 'play_timeout'),
    ('driver', 'idle_close'),
    ('driver', 'probe_while_playing'),
    ('game', 'url'),
    ('logging', 'verbosity'),
    ('logging', 'bus_enabled'),
})

# Options the Selenium worker must be respawned to observe.
WORKER_RESTART_OPTIONS = frozenset({
    ('browser', 'binary'),
    ('browser', 'headless'),
    ('browser', 'version'),
    ('browser', 'chromedriver'),
    ('browser', 'user_data_dir'),
    ('driver', 'cache_dir'),
})


@dataclass(frozen=True)
class ConfigChange:
    group: str
    name: str
    value: Any

    def as_dict(self) -> dict:
        return {'group': self.group, 'name': self.name, 'value': self.value}

    @classmethod
    def from_dict(cls, value: dict) -> 'ConfigChange':
        return cls(str(value.get('group') or DEFAULT_GROUP), str(value['name']), value.get('value'))


class ConfigRestartRequired(RuntimeError):
    """The option is valid but cannot be applied to the running process/worker."""

    def __init__(self, scope: str):
        super().__init__(f'{scope} restart required')
        self.scope = scope


class ConfigUnknownOption(ValueError):
    pass


def _group_name(group: str | None) -> str:
    return group or DEFAULT_GROUP


def _find_group(group: str):
    for candidate in opts._GROUPS:
        if candidate.name == group:
            return candidate
    raise ConfigUnknownOption(f'Unknown configuration group: {group}')


def _find_opt(group, name: str):
    for opt in opts._OPTS.get(group, ()):
        if opt.name == name:
            return opt
    raise ConfigUnknownOption(f'Unknown configuration option: {group.name}.{name}')


def _normalise_changes(values: Iterable[dict | ConfigChange] | None) -> list[ConfigChange]:
    result = []
    for value in values or ():
        if isinstance(value, ConfigChange):
            result.append(value)
        elif isinstance(value, dict) and value.get('name'):
            result.append(ConfigChange.from_dict(value))
    return result


class ConfigManager:
    """Single writer for runtime configuration inside one process."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._revision = 0
        self._subscribers: list[Callable[..., None]] = []
        self._bus_started = False

    @property
    def revision(self) -> int:
        with self._lock:
            return self._revision

    def prime(self, revision: int) -> None:
        """Set the starting revision after a snapshot without reapplying values."""
        if not isinstance(revision, int):
            return
        with self._lock:
            if revision > self._revision:
                self._revision = revision

    def start(self) -> None:
        """Subscribe to bus events. Safe before the bus is started."""
        with self._lock:
            if self._bus_started:
                return
            self._bus_started = True
        try:
            from ..utils.bus import bus
            bus.subscribe('config.changed', self._on_bus_event)
        except Exception:
            log.exception('Failed to subscribe configuration manager to the bus')

    def subscribe(self, callback: Callable[..., None]) -> None:
        with self._lock:
            if callback not in self._subscribers:
                self._subscribers.append(callback)

    def unsubscribe(self, callback: Callable[..., None]) -> None:
        with self._lock:
            if callback in self._subscribers:
                self._subscribers.remove(callback)

    def restart_scope(self, group: str | None, name: str) -> str | None:
        key = (_group_name(group), name)
        if key in HOT_OPTIONS:
            return None
        if key in WORKER_RESTART_OPTIONS:
            return 'worker'
        return 'app'

    def is_hot(self, group: str | None, name: str) -> bool:
        return (_group_name(group), name) in HOT_OPTIONS

    def hot_changes(self) -> list[dict]:
        with self._lock:
            return self._hot_changes_locked()

    def _hot_changes_locked(self) -> list[dict]:
        changes = []
        for group_name, name in sorted(HOT_OPTIONS):
            group = _find_group(group_name)
            _find_opt(group, name)
            changes.append(ConfigChange(group_name, name, opts._get(opts.CONF, group, name)).as_dict())
        return changes

    def snapshot(self) -> dict:
        with self._lock:
            return {
                'revision': self._revision,
                'hot': self._hot_changes_locked(),
                'values': opts.snapshot(),
            }

    def describe(self) -> dict:
        """Return the runtime snapshot with option metadata for the web UI."""
        with self._lock:
            settings = opts.describe_options()
            for entry in settings:
                scope = self.restart_scope(entry['group'], entry['name'])
                entry.update(hot=scope is None, restart=scope)
            return {**self.snapshot(), 'options': settings}

    def update(self, group: str | None, name: str, value: Any, source: str = 'runtime') -> dict:
        """Apply a runtime override and publish it.

        Raises :class:`ConfigRestartRequired` for options that cannot change in
        the running process or browser worker.
        """
        group_name = _group_name(group)
        opts.register_options(opts.CONF)
        target = _find_group(group_name)
        _find_opt(target, name)
        scope = self.restart_scope(group_name, name)
        if scope == 'app':
            raise ConfigRestartRequired('app')

        with self._lock:
            opts._set(opts.CONF, target, name, value)
            self._revision += 1
            revision = self._revision
            hot = self._hot_changes_locked()
            change = ConfigChange(group_name, name, opts._get(opts.CONF, target, name)).as_dict()

        payload = {
            'revision': revision,
            'source': source,
            'changes': [change],
            'hot': hot,
        }
        if scope == 'worker':
            payload['restart'] = 'worker'
        self._notify(payload)
        self._publish(payload)
        return payload

    def announce(self, changes: Iterable[ConfigChange | dict], source: str = 'external') -> dict:
        """Publish a non-``CONF`` change (for example a saved JSON config)."""
        normalised = _normalise_changes(changes)
        with self._lock:
            self._revision += 1
            payload = {
                'revision': self._revision,
                'source': source,
                'changes': [change.as_dict() for change in normalised],
                'hot': self._hot_changes_locked(),
            }
        self._notify(payload)
        self._publish(payload)
        return payload

    def apply_event(self, payload: dict) -> bool:
        """Apply an event in a child process. Stale revisions are ignored."""
        if not isinstance(payload, dict):
            return False
        revision = payload.get('revision')
        if not isinstance(revision, int):
            return False

        changes = _normalise_changes(payload.get('changes'))
        hot = _normalise_changes(payload.get('hot'))

        with self._lock:
            if revision <= self._revision:
                return False
            opts.register_options(opts.CONF)
            if hot:
                for change in hot:
                    if not self.is_hot(change.group, change.name):
                        continue
                    group = _find_group(change.group)
                    _find_opt(group, change.name)
                    opts._set(opts.CONF, group, change.name, change.value)
            else:
                for change in changes:
                    if change.group == JSON_GROUP or not self.is_hot(change.group, change.name):
                        continue
                    group = _find_group(change.group)
                    _find_opt(group, change.name)
                    opts._set(opts.CONF, group, change.name, change.value)
            self._revision = revision

        self._notify(payload)
        return True

    def _notify(self, payload: dict) -> None:
        with self._lock:
            subscribers = list(self._subscribers)
        for callback in subscribers:
            try:
                callback(changes=tuple(payload.get('changes') or ()),
                         revision=payload.get('revision'),
                         source=payload.get('source'),
                         hot=tuple(payload.get('hot') or ()),
                         restart=payload.get('restart'))
            except Exception:
                log.exception('Configuration subscriber failed')
        try:
            config_changed.send(self,
                                changes=tuple(payload.get('changes') or ()),
                                revision=payload.get('revision'),
                                source=payload.get('source'),
                                hot=tuple(payload.get('hot') or ()),
                                restart=payload.get('restart'))
        except Exception:
            log.exception('Configuration signal failed')

    def _publish(self, payload: dict) -> None:
        try:
            from ..utils.bus import bus
            if bus.running:
                bus.publish('config.changed', payload)
        except Exception:
            log.exception('Failed to publish configuration change')

    def _on_bus_event(self, _topic: str, payload: Any) -> None:
        self.apply_event(payload)

    def reset_for_tests(self) -> None:
        with self._lock:
            self._revision = 0
            self._bus_started = False


config_manager = ConfigManager()
