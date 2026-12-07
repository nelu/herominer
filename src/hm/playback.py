"""One local Macro Recorder playback shared by the driver and HTTP processes."""
from contextlib import contextmanager, closing
from pathlib import Path
import json
import secrets
import shutil
import sqlite3
import time

from . import settings


class CallbackError(Exception):
    def __init__(self, code, status=400):
        super().__init__(code)
        self.code, self.status = code, status


@contextmanager
def transaction(wait=5):
    root = Path(settings.INPUT_HTTP_DIR)
    root.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(root / 'playback.db', timeout=wait)) as db, db:
        try:
            db.execute('BEGIN IMMEDIATE')
        except sqlite3.OperationalError as exc:
            if wait == 0 and exc.sqlite_errorcode == sqlite3.SQLITE_BUSY:
                raise CallbackError('busy', 409) from exc
            raise
        db.execute('CREATE TABLE IF NOT EXISTS playback (token TEXT PRIMARY KEY, state TEXT, deadline REAL)')
        db.execute('CREATE TABLE IF NOT EXISTS calls (id TEXT PRIMARY KEY, signature TEXT, reply TEXT)')
        db.execute('CREATE TABLE IF NOT EXISTS playback_results (token TEXT PRIMARY KEY, value TEXT)')
        yield db


def begin(timeout):
    with transaction(wait=0) as db:  # a new playback must never queue behind a callback
        if db.execute('SELECT 1 FROM playback').fetchone():
            raise CallbackError('busy', 409)
        token = secrets.token_hex(24)
        (settings.INPUT_HTTP_DIR / token).mkdir()
        db.execute('INSERT INTO playback VALUES (?, ?, ?)', (token, 'reserved', time.time() + timeout))
        return token


def arm(token):
    with transaction() as db:
        db.execute("UPDATE playback SET state='starting' WHERE token=? AND state='reserved'", (token,))


def claim():
    with transaction() as db:
        row = db.execute("SELECT token FROM playback WHERE state='starting' AND deadline>?", (time.time(),)).fetchone()
        if not row:
            raise CallbackError('no_pending_playback', 409)
        db.execute("UPDATE playback SET state='playing'")
        return row[0]


def active(db, token):
    if not db.execute("SELECT 1 FROM playback WHERE token=? AND state='playing' AND deadline>?",
                      (token, time.time())).fetchone():
        raise CallbackError('expired_run', 409)


def revoke(token):
    with transaction() as db:
        db.execute("UPDATE playback SET state='stopping' WHERE token=?", (token,))


def release(token):
    with transaction() as db:
        if db.execute('DELETE FROM playback WHERE token=?', (token,)).rowcount:
            db.execute('DELETE FROM calls')
            db.execute('DELETE FROM playback_results WHERE token=?', (token,))
            shutil.rmtree(settings.INPUT_HTTP_DIR / token, ignore_errors=True)


def get_run(token):
    """Non-blocking read of a run's state and terminal result."""
    root = Path(settings.INPUT_HTTP_DIR)
    if not (root / 'playback.db').is_file():
        return None, None
    try:
        with closing(sqlite3.connect(root / 'playback.db', timeout=1)) as db:
            row = db.execute('SELECT state FROM playback WHERE token=?', (token,)).fetchone()
            if not row:
                return None, None
            result = db.execute('SELECT value FROM playback_results WHERE token=?', (token,)).fetchone()
            return row[0], (json.loads(result[0]) if result else None)
    except sqlite3.Error:
        return None, None


def deliver(token, call, signature, prepare, terminal=False):
    """Reserve before effects. Even a service crash leaves an uncertain call non-retryable."""
    with transaction() as db:
        active(db, token)
        saved = db.execute('SELECT signature,reply FROM calls WHERE id=?', (call,)).fetchone()
        if saved:
            if saved[0] != signature:
                raise CallbackError('call_conflict', 409)
            if saved[1] is None:
                raise CallbackError('delivery_uncertain', 409)
            return saved[1]
        handler = prepare()  # read and validate all inputs before reserving a call
        db.execute('INSERT INTO calls VALUES (?,?,NULL)', (call, signature))
    with transaction() as db:
        active(db, token)  # may have timed out since reservation
        outcome = handler()  # lock prevents a timeout or another playback crossing these effects
        reply, result = outcome if isinstance(outcome, tuple) else (outcome, None)
        db.execute('UPDATE calls SET reply=? WHERE id=?', (reply, call))
        if terminal:
            db.execute("INSERT OR REPLACE INTO playback_results VALUES (?, ?)",
                       (token, json.dumps(result)))
            db.execute("UPDATE playback SET state='finished' WHERE token=?", (token,))
        return reply

