# Task definitions moved to hm.tasks.catalog, which reads the configuration on
# demand. This module intentionally has no import-time side effects.
from . import config  # noqa: F401
from .. import shop  # noqa: F401
