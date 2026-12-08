import json
import logging
import os
import threading
from logging.handlers import TimedRotatingFileHandler

from ..settings import APP_LOG_FILE

# Create a log formatter
log_formatter = logging.Formatter("%(asctime)s - [%(process)d] - %(levelname)s - [%(name)s] - %(message)s")

# ** Console Handler** (Logs to terminal)
console_handler = logging.StreamHandler()
console_handler.setFormatter(log_formatter)

logfile_handler = None
APP_LOG_VERBOSITY = 1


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
            child_ep = os.environ.get("HM_BUS_INGEST_ENDPOINT")
            if child_ep:
                import zmq
                sock = self._get_child_push(child_ep)
                sock.send_multipart(
                    [topic.encode("utf-8"), json.dumps(payload).encode("utf-8")],
                    flags=zmq.NOBLOCK,
                )
                return

            from .bus import bus
            if bus.running:
                bus.publish(topic, payload)
        except Exception:
            pass


zmq_handler = ZmqLogHandler()


def setLogging(log_file=None):
    """Set up logging with a timed rotating file handler."""
    global logfile_handler

    if log_file is not None:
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


def logger(name=None):
    global logfile_handler

    l = logging.getLogger(name)

    l.setLevel(level=APP_LOG_VERBOSITY * 10)
    if not any(isinstance(handler, logging.StreamHandler) and not isinstance(handler, ZmqLogHandler)
               for handler in l.handlers):
        l.addHandler(console_handler)

    if (os.environ.get('HM_DISABLE_BUS_LOGGING') != '1'
            and os.environ.get('HM_DISABLE_DB_LOGGING') != '1'
            and os.environ.get('HM_DISABLE_REDIS_LOGGING') != '1'):
        if zmq_handler not in l.handlers:
            l.addHandler(zmq_handler)

    if logfile_handler and logfile_handler not in l.handlers:
        l.addHandler(logfile_handler)

    l.propagate = False

    return l


setLogging(APP_LOG_FILE)
