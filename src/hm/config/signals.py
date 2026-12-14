"""Configuration change signals shared by the daemon, web and worker code."""
from blinker import signal

# Sent for both process configuration (``CONF``) and stored JSON configuration.
# Subscribers receive ``changes`` as a tuple of ``ConfigChange.as_dict()``
# mappings, plus ``revision``, ``source`` and optionally ``restart``.
config_changed = signal('config-changed')
