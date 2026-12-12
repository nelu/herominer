"""Minimal oslo.config bootstrap used by the daemon lifecycle.

Step 2 of the migration replaces this with the full typed configuration
surface. Until then, this module only parses the shared ``ConfigOpts``
instance so oslo.service and future options use one configuration object.
"""
from __future__ import annotations

from oslo_config import cfg

CONF = cfg.CONF

_initialized = False


def initialize() -> None:
    global _initialized
    if _initialized:
        return

    # settings loads .env before the environment is consulted.
    from .. import settings  # noqa: F401

    CONF(args=[], project="herominer")
    _initialized = True
