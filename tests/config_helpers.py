"""Helpers for tests that isolate configuration state."""
from contextlib import contextmanager

from hm.config.opts import CONF, register_options


@contextmanager
def config_overrides(**values):
    """Temporarily override resolved options by group, then restore them.

    Keys use ``group__option`` (double underscore), e.g. ``paths__profile_dir``.
    An override is applied to ``CONF`` so every consumer sees one value.
    """
    register_options(CONF)
    applied = []
    for key, value in values.items():
        group, _, option = key.partition('__')
        target = None if group == 'DEFAULT' else group
        old = CONF[option] if target is None else getattr(getattr(CONF, target), option)
        CONF.set_override(option, value, group=target)
        applied.append((option, target, old))
    try:
        yield CONF
    finally:
        for option, target, old in reversed(applied):
            CONF.set_override(option, old, group=target)
