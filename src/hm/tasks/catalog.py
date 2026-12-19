"""Declarative task catalog built from the component JSON configuration.

The catalog is the single description of every scheduled job.  It replaces the
import-time ``schedule_*`` calls with a pure function that can be evaluated
again whenever configuration changes, so the scheduler can reconcile live work
without restarting the process.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime, time, timedelta
from typing import Any, Iterable

from pytimeparse import parse

from ..timeutil import app_now, app_tz


@dataclass(frozen=True)
class TaskSpec:
    name: str
    function: Any
    args: tuple = ()
    interval_seconds: int | None = None
    at: str | None = None
    before: str | None = None
    after: str | None = None
    once: bool = False
    tags: tuple[str, ...] = ()
    source: str | None = None

    @property
    def daily_at(self) -> str | None:
        return self.at if (self.interval_seconds or 86400) == 86400 else None

    def with_function(self, function: Any, args: Iterable[Any] = ()) -> 'TaskSpec':
        return replace(self, function=function, args=tuple(args))


def _field(task, name, default=None):
    if isinstance(task, dict):
        return task.get(name, default)
    return getattr(task, name, default)


def _parse_time(value: str) -> time:
    return datetime.strptime(value, "%H:%M:%S").time()


def _app_time(value: datetime) -> datetime:
    zone = app_tz()
    return value.replace(tzinfo=zone) if value.tzinfo is None else value.astimezone(zone)


def next_at_run(at: str, now: datetime | None = None) -> float:
    now = app_now() if now is None else _app_time(now)
    wall_time = _parse_time(at)
    target = datetime.combine(now.date(), wall_time, now.tzinfo).timestamp()
    # Compare instants so a repeated clock hour does not schedule a second run.
    if target <= now.timestamp():
        target = datetime.combine(now.date() + timedelta(days=1), wall_time, now.tzinfo).timestamp()
    return target


def within_window(task, now: datetime | None = None) -> bool:
    """Return whether ``now`` is inside the task's ``after``/``before`` window.

    ``after`` is inclusive and ``before`` is exclusive, matching the legacy
    scheduling behaviour.
    """
    now = app_now() if now is None else _app_time(now)
    current = now.time()

    before = _field(task, "before")
    if before and current >= _parse_time(before):
        return False

    after = _field(task, "after")
    if after and current < _parse_time(after):
        return False

    return True


def next_window_open(task, at: datetime) -> datetime:
    """Return the first moment at or after ``at`` when the task may run."""
    at = _app_time(at)
    if within_window(task, at):
        return at

    after = _field(task, "after")
    before = _field(task, "before")
    today = at.date()

    if after:
        candidate = datetime.combine(today, _parse_time(after), at.tzinfo)
        if at.time() < candidate.time():
            # During a repeated hour the opening may have already happened once.
            if candidate.timestamp() < at.timestamp():
                candidate = candidate.replace(fold=1)
            return candidate
        if not before:
            return candidate + timedelta(days=1)

    if before and at.time() >= _parse_time(before):
        target = after or "00:00:00"
        return datetime.combine(today + timedelta(days=1), _parse_time(target), at.tzinfo)

    return at


def interval_of(config) -> int | None:
    interval = _field(config, "interval")
    if interval:
        seconds = parse(interval) if isinstance(interval, str) else interval
        return int(seconds) if seconds is not None else None
    return 86400 if _field(config, "at") else None


def spec_from_config(name: str, config, source: str | None = None) -> TaskSpec | None:
    if not config:
        return None

    interval_seconds = interval_of(config)
    at = _field(config, "at")
    if not interval_seconds and not at:
        return None

    function = _field(config, "function") or name
    return TaskSpec(
        name=name,
        function=function,
        args=tuple(_field(config, "args") or ()),
        interval_seconds=interval_seconds,
        at=at,
        before=_field(config, "before"),
        after=_field(config, "after"),
        once=bool(_field(config, "once")),
        tags=tuple(_field(config, "tags") or ()),
        source=source,
    )


def _validate_task(name: str, config) -> None:
    if not isinstance(config, dict):
        raise ValueError(f'{name}: task configuration must be an object')

    interval = config.get('interval')
    if interval is not None:
        seconds = parse(interval) if isinstance(interval, str) else interval
        if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or seconds <= 0:
            raise ValueError(f'{name}: invalid interval {interval!r}')

    function = config.get('function')
    if function is not None and (not isinstance(function, str) or not function.strip()):
        raise ValueError(f'{name}: function must be a dotted path string')

    args = config.get('args')
    if args is not None and not isinstance(args, (list, tuple)):
        raise ValueError(f'{name}: args must be a list')

    tags = config.get('tags')
    if tags is not None and not isinstance(tags, (list, tuple)):
        raise ValueError(f'{name}: tags must be a list')

    for field in ('at', 'before', 'after'):
        value = config.get(field)
        if value is None:
            continue
        try:
            if not isinstance(value, str):
                raise ValueError
            datetime.strptime(value, '%H:%M:%S')
        except ValueError as exc:
            raise ValueError(f'{name}: {field} must be "HH:MM:SS"') from exc


def validate_config(name: str, data) -> None:
    """Reject writable JSON that the live task catalog could not load."""
    if not isinstance(data, dict):
        raise ValueError('Configuration content must be a JSON object')
    tasks = data.get('tasks')
    if tasks is not None:
        if not isinstance(tasks, dict):
            raise ValueError('"tasks" must be a JSON object')
        for task_name, task in tasks.items():
            _validate_task(f'{name}:{task_name}', task)
    if name == 'shop.json' and data.get('city_shop') is not None:
        shops = data.get('city_shop')
        if not isinstance(shops, dict):
            raise ValueError('"city_shop" must be a JSON object')
        for shop_name, shop in shops.items():
            _validate_task(f'{name}:city_shop.{shop_name}', shop)


def _specs_from(tasks, source: str) -> list[TaskSpec]:
    specs = []
    for name, config in (tasks or {}).items():
        spec = spec_from_config(name, config, source)
        if spec is None:
            continue
        specs.append(spec)
    return specs


def _component_configs():
    from ..game.settings import config as game_config
    from ..game.heroes.settings import config as heroes_config
    from ..game.guild.settings import config as guild_config
    from ..game.grow import config as grow_config
    from ..game.chat import config as chat_config
    from ..game.social import config as social_config
    from ..game.city.settings import config as city_config

    return [
        ("city-lobby.json", city_config),
        ("shop.json", None),
        ("heroes.json", heroes_config),
        ("guild.json", guild_config),
        ("grow.json", grow_config),
        ("game.json", game_config),
        ("chat.json", chat_config),
        ("social.json", social_config),
    ]


def shop_specs(shop_conf) -> list[TaskSpec]:
    """Return the generated ``city_shop.buy_items-<shop>`` jobs."""
    shops = (shop_conf or {}).get("city_shop") or {}
    return [
        TaskSpec(
            name=f"city_shop.buy_items-{shop_name}",
            function="game.shop.buy_items",
            args=(shop_name,),
            interval_seconds=interval_of(conf),
            at=conf.get("at"),
            before=conf.get("before"),
            after=conf.get("after"),
            once=bool(conf.get("once")),
            tags=tuple(conf.get("tags") or ()),
            source="shop.json",
        )
        for shop_name, conf in shops.items()
        if interval_of(conf) or conf.get("at")
    ]


def component_specs() -> list[TaskSpec]:
    """Build the full catalog from the component JSON files.

    Order mirrors the historical registration order so that equal due times
    keep a deterministic priority.
    """
    from ..game import shop

    specs: list[TaskSpec] = []
    for source, loader in _component_configs():
        if source == "shop.json":
            shop_conf = shop.shop_config()
            specs.extend(_specs_from(shop_conf.get("tasks"), source))
            specs.extend(shop_specs(shop_conf))
            continue

        tasks = dict((loader() or {}).get("tasks") or {})
        if source == "game.json":
            tasks.pop("game.social.check_bonus_links", None)
        elif source == "chat.json":
            tasks.pop("game.chat.announce_bonus_links", None)
        specs.extend(_specs_from(tasks, source))

    return specs
