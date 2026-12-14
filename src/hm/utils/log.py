import json
import logging
from logging.handlers import TimedRotatingFileHandler
import os
import threading

from oslo_log import log as oslo_logging

from ..config.opts import CONF, LOGGING, PATHS

# Verbosity (0-4) to the effective root level. 0 leaves the level NOTSET so
# library defaults decide; 1-4 are explicit.
VERBOSITY_LEVELS = {
    0: logging.NOTSET,
    1: logging.DEBUG,
    2: logging.INFO,
    3: logging.WARNING,
    4: logging.ERROR,
}


def _conf_value(group, name, default=None):
    """Read an option without assuming configuration has been loaded."""
    try:
        target = CONF if group is None else getattr(CONF, group.name)
        return getattr(target, name)
    except Exception:
        return default

# Create a log formatter
log_formatter = logging.Formatter("%(asctime)s - [%(process)d] - %(levelname)s - [%(name)s] - %(message)s")

# ** Console Handler** (Logs to terminal)
console_handler = logging.StreamHandler()
console_handler.setFormatter(log_formatter)

logfile_handler = None


class ZmqLogHandler(logging.Handler):
    def __init__(self):
        super().__init__()
        self._child_local = threading.local()
        self._child_ctx = None
        self._child_endpoint = None
        self._lock = threading.Lock()

    def _get_child_push(self, endpoint: str):
        import zmq
        sock = getattr(self._child_local, "sock", None)
        ep = getattr(self._child_local, "endpoint", None)
        if sock is None or sock.closed or ep != endpoint:
            with self._lock:
                if self._child_ctx is None or self._child_ctx.closed:
                    self._child_ctx = zmq.Context(io_threads=1)
                ctx = self._child_ctx
            sock = ctx.socket(zmq.PUSH)
            sock.setsockopt(zmq.LINGER, 0)
            sock.setsockopt(zmq.SNDHWM, 5000)
            sock.connect(endpoint)
            self._child_local.sock = sock
            self._child_local.endpoint = endpoint
        return sock

    def emit(self, record):
        try:
            payload = {
                "created_at": record.created,
                "process": record.process,
                "level": record.levelname,
                "name": record.name,
                "message": record.getMessage(),
            }
            topic = f"log.{record.levelname}.{record.name}"
            child_ep = _conf_value(LOGGING, 'ingest_endpoint')
            if child_ep:
                import zmq
                sock = self._get_child_push(child_ep)
                sock.send_multipart(
                    [topic.encode("utf-8"), json.dumps(payload).encode("utf-8")],
                    flags=zmq.NOBLOCK,
                )
                return

            if not _conf_value(LOGGING, 'bus_enabled', True):
                return
            from .bus import bus
            if bus.running:
                bus.publish(topic, payload)
        except Exception:
            pass


zmq_handler = ZmqLogHandler()


def setLogging(log_file=None):
    """Install the daily rotating file handler once."""
    global logfile_handler

    if log_file and logfile_handler is None:
        logs_dir = os.path.dirname(log_file)

        if logs_dir and not os.path.exists(logs_dir):
            os.makedirs(logs_dir, exist_ok=True)

        if os.path.exists(logs_dir) and not os.path.isdir(log_file):
            logfile_handler = TimedRotatingFileHandler(
                filename=log_file,
                when="midnight",
                interval=1,
                backupCount=7,
                encoding="utf-8",
                utc=True
            )

            logfile_handler.setFormatter(log_formatter)
            logfile_handler.suffix = "%Y-%m-%d"

    return logfile_handler


_managed_loggers: list[logging.Logger] = []


def _apply_verbosity():
    level = _verbosity_level()
    if level == logging.NOTSET:
        return
    # oslo.log derives the root level from --debug; honour verbosity after it.
    logging.getLogger().setLevel(level)
    for managed in list(_managed_loggers):
        managed.setLevel(level)


def _on_config_change(*, changes=(), **_kwargs):
    if any(change.get('group') == 'logging' and change.get('name') == 'verbosity'
           for change in changes):
        _apply_verbosity()


def configure_logging():
    """Configure oslo.log once, then install the application handlers."""
    oslo_logging.setup(CONF, 'herominer')

    _apply_verbosity()

    setLogging(_conf_value(PATHS, 'log_file'))
    root = logging.getLogger()
    if logfile_handler is not None and logfile_handler not in root.handlers:
        root.addHandler(logfile_handler)
    if zmq_handler not in root.handlers:
        root.addHandler(zmq_handler)


def _bus_logging_enabled() -> bool:
    return bool(_conf_value(LOGGING, 'bus_enabled', True))


def _verbosity_level() -> int:
    verbosity = _conf_value(LOGGING, 'verbosity', 1)
    return VERBOSITY_LEVELS.get(verbosity, logging.DEBUG)


def logger(name=None):
    l = logging.getLogger(name)
    l.propagate = False
    if l not in _managed_loggers:
        _managed_loggers.append(l)

    level = _verbosity_level()
    if level != logging.NOTSET:
        l.setLevel(level)

    if not any(isinstance(h, logging.StreamHandler) and not isinstance(h, ZmqLogHandler)
               for h in l.handlers):
        l.addHandler(console_handler)
    if zmq_handler not in l.handlers:
        l.addHandler(zmq_handler)
    if logfile_handler is not None and logfile_handler not in l.handlers:
        l.addHandler(logfile_handler)

    return l


from ..config.runtime import config_manager  # noqa: E402

config_manager.subscribe(_on_config_change)
