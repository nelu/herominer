import logging
import os
from logging.handlers import TimedRotatingFileHandler

from ..settings import APP_LOG_FILE
from . import store

# Create a log formatter
log_formatter = logging.Formatter("%(asctime)s - [%(process)d] - %(levelname)s - [%(name)s] - %(message)s")

# ** Console Handler** (Logs to terminal)
console_handler = logging.StreamHandler()
console_handler.setFormatter(log_formatter)

logfile_handler = None
APP_LOG_VERBOSITY = 1


class SqliteLogHandler(logging.Handler):
    def emit(self, record):
        try:
            store.append_log(record.process, record.levelname, record.name, record.getMessage())
        except Exception:
            pass


sqlite_handler = SqliteLogHandler()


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
    if not any(isinstance(handler, logging.StreamHandler) and not isinstance(handler, SqliteLogHandler)
               for handler in l.handlers):
        l.addHandler(console_handler)

    if os.environ.get('HM_DISABLE_DB_LOGGING') != '1' and os.environ.get('HM_DISABLE_REDIS_LOGGING') != '1':
        if sqlite_handler not in l.handlers:
            l.addHandler(sqlite_handler)

    if logfile_handler and logfile_handler not in l.handlers:
        l.addHandler(logfile_handler)

    l.propagate = False

    return l


setLogging(APP_LOG_FILE)
