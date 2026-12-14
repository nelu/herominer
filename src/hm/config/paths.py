"""Filesystem roots and packaged resource locations.

These are not user options: they describe where the application itself lives,
so they are resolved from the module location and the process executable.
Writable locations are options in :mod:`hm.config.opts`.
"""
from __future__ import annotations

import os
from pathlib import Path
import sys

_COMPILED = globals().get('__compiled__')
IS_COMPILED = _COMPILED is not None or bool(getattr(sys, 'frozen', False))
PACKAGE_DIR = Path(__file__).resolve().parents[1]
SOURCE_ROOT = PACKAGE_DIR.parent.parent
IS_SOURCE = (not IS_COMPILED and PACKAGE_DIR.parent.name == 'src'
             and (SOURCE_ROOT / 'pyproject.toml').is_file())
# Read-only defaults shipped beside the code (or in the one-file bundle).
DEFAULT_CONFIG_DIR = (SOURCE_ROOT / 'config' / 'default' if IS_SOURCE
                      else PACKAGE_DIR / '_defaults')


def get_app_dir() -> Path:
    """Return the runtime root used to locate ``.env`` and writable files."""
    if _COMPILED is not None:
        return Path(_COMPILED.containing_dir).resolve()
    if IS_COMPILED:
        return Path(sys.executable).resolve().parent
    if IS_SOURCE:
        return SOURCE_ROOT
    return Path(os.environ.get('LOCALAPPDATA', Path.home())) / 'HeroMiner'
