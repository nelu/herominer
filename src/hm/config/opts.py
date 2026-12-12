"""Minimal oslo.config bootstrap for migration feature flags.

Step 2 of the migration replaces this with the full typed configuration
surface. This module only provides the ``[migration]`` group so later
milestones can select an implementation without changing the flag name.
"""
from __future__ import annotations

import os

from oslo_config import cfg

CONF = cfg.CONF

_MIGRATION_GROUP = cfg.OptGroup(
    name="migration",
    title="Migration feature flags",
)

CONF.register_group(_MIGRATION_GROUP)
CONF.register_opts(
    [
        cfg.StrOpt(
            "lifecycle",
            default="native",
            choices=("native", "oslo"),
            help="Daemon lifecycle implementation: native or oslo.",
        ),
    ],
    group=_MIGRATION_GROUP,
)

_initialized = False


def _initialize() -> None:
    global _initialized
    if _initialized:
        return

    # settings loads .env before the environment is consulted.
    from .. import settings  # noqa: F401

    CONF(args=[], project="herominer")
    env_value = os.environ.get("HM_MIGRATION_LIFECYCLE")
    if env_value:
        CONF.set_override("lifecycle", env_value, group="migration")
    _initialized = True


def lifecycle_backend() -> str:
    """Return the selected lifecycle implementation: ``native`` or ``oslo``."""
    _initialize()
    return CONF.migration.lifecycle


def lifecycle_is_oslo() -> bool:
    """Return True when the oslo.service lifecycle is selected."""
    return lifecycle_backend() == "oslo"
