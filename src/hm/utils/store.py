"""Portable SQLite state used by the daemon, web server and Huey worker."""
from contextlib import contextmanager
import json
import sqlite3
import threading
import time
from pathlib import Path

from .. import settings


class StoreError(Exception):
    pass


_local = threading.local()
_log_writes = 0
_log_lock = threading.Lock()

SCHEMA = """
create table if not exists kv (
    key text primary key,
    value text not null,
    expires_at real
);
create table if not exists hash_meta (
    name text primary key,
    expires_at real
);
create table if not exists hash_field (
    name text not null,
    field text not null,
    value text not null,
    primary key (name, field)
);
create table if not exists events (
    id integer primary key autoincrement,
    channel text not null,
    value text not null,
    created_at real not null
);
create index if not exists events_created_at on events (created_at);
create table if not exists logs (
    id integer primary key autoincrement,
    created_at real not null,
    process text,
    level text,
    name text,
    message text
);
create table if not exists task_schedule (
    name text primary key,
    interval_seconds integer not null,
    next_run real not null,
    updated_at real not null
);
"""


def _path():
    return Path(settings.STATE_DB_PATH)


def conn():
    path = _path()
    current = getattr(_local, 'conn', None)
    current_path = getattr(_local, 'path', None)
    if current is not None and current_path != path:
        current.close()
        current = None
    if current is None:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            current = sqlite3.connect(str(path), timeout=5, isolation_level=None)
            current.row_factory = sqlite3.Row
            current.execute('pragma journal_mode=wal')
            current.execute('pragma synchronous=normal')
            current.execute('pragma busy_timeout=5000')
            current.executescript(SCHEMA)
        except (OSError, sqlite3.Error) as exc:
            raise StoreError(str(exc)) from exc
        _local.conn = current
        _local.path = path
    return current


def reset_connections():
    current = getattr(_local, 'conn', None)
    if current is not None:
        current.close()
    _local.conn = None
    _local.path = None


@contextmanager
def _tx(immediate=False):
    db = conn()
    db.execute('begin immediate' if immediate else 'begin')
    try:
        yield db
    except BaseException:
        db.rollback()
        raise
    else:
        db.commit()


def _dumps(value):
    return json.dumps(value)


def _loads(value):
    return json.loads(value) if value is not None else None


def _purge_kv(db, key, now):
    db.execute('delete from kv where key=? and expires_at is not null and expires_at<=?', (key, now))


def _purge_hash(db, name, now):
    row = db.execute('select expires_at from hash_meta where name=?', (name,)).fetchone()
    if row is not None and row[0] is not None and row[0] <= now:
        db.execute('delete from hash_field where name=?', (name,))
        db.execute('delete from hash_meta where name=?', (name,))


def get_value(key):
    now = time.time()
    db = conn()
    _purge_kv(db, key, now)
    row = db.execute('select value from kv where key=?', (key,)).fetchone()
    return _loads(row[0]) if row else None


def set_value(key, value, expire=None):
    now = time.time()
    expires_at = now + expire if expire else None
    with _tx() as db:
        db.execute('insert into kv (key, value, expires_at) values (?, ?, ?) '
                   'on conflict(key) do update set value=excluded.value, expires_at=excluded.expires_at',
                   (key, _dumps(value), expires_at))
    return True


def delete_value(key):
    with _tx() as db:
        return db.execute('delete from kv where key=?', (key,)).rowcount


def exists(key):
    now = time.time()
    db = conn()
    _purge_kv(db, key, now)
    return db.execute('select 1 from kv where key=?', (key,)).fetchone() is not None


def ttl(key):
    now = time.time()
    db = conn()
    _purge_kv(db, key, now)
    row = db.execute('select expires_at from kv where key=?', (key,)).fetchone()
    if row is None:
        return -2
    return -1 if row[0] is None else max(0, int(row[0] - now))


def hget(name, field):
    db = conn()
    _purge_hash(db, name, time.time())
    row = db.execute('select value from hash_field where name=? and field=?', (name, field)).fetchone()
    return row[0] if row else None


def hset(name, key=None, value=None, mapping=None):
    created = 0
    with _tx(immediate=True) as db:
        _purge_hash(db, name, time.time())
        entries = dict(mapping or {})
        if key is not None:
            entries[key] = value
        for field, field_value in entries.items():
            current = db.execute('select 1 from hash_field where name=? and field=?',
                                 (name, field)).fetchone()
            db.execute('insert into hash_field (name, field, value) values (?, ?, ?) '
                       'on conflict(name, field) do update set value=excluded.value',
                       (name, field, _dumps(field_value)))
            created += 0 if current else 1
    return created


def hset_mapping(name, mapping):
    return hset(name, mapping=mapping)


def hgetall(name):
    db = conn()
    _purge_hash(db, name, time.time())
    rows = db.execute('select field, value from hash_field where name=?', (name,)).fetchall()
    return {row[0]: row[1] for row in rows}


def hexists(name, field):
    return hget(name, field) is not None


def hdel(name, field):
    with _tx() as db:
        return db.execute('delete from hash_field where name=? and field=?', (name, field)).rowcount


def hlen(name):
    db = conn()
    _purge_hash(db, name, time.time())
    return db.execute('select count(*) from hash_field where name=?', (name,)).fetchone()[0]


def expire(name, seconds):
    now = time.time()
    with _tx(immediate=True) as db:
        _purge_hash(db, name, now)
        if not db.execute('select 1 from hash_field where name=? limit 1', (name,)).fetchone():
            return False
        db.execute('insert into hash_meta (name, expires_at) values (?, ?) '
                   'on conflict(name) do update set expires_at=excluded.expires_at',
                   (name, now + seconds))
        return True


def hash_ttl(name):
    now = time.time()
    db = conn()
    _purge_hash(db, name, now)
    row = db.execute('select expires_at from hash_meta where name=?', (name,)).fetchone()
    if row is None:
        return -2
    return -1 if row[0] is None else max(0, int(row[0] - now))


def delete_hash(name):
    with _tx(immediate=True) as db:
        removed = db.execute('delete from hash_field where name=?', (name,)).rowcount
        meta = db.execute('delete from hash_meta where name=?', (name,)).rowcount
        return 1 if removed or meta else 0


def increment(name, field, amount=1):
    with _tx(immediate=True) as db:
        _purge_hash(db, name, time.time())
        row = db.execute('select value from hash_field where name=? and field=?', (name, field)).fetchone()
        try:
            current = int(_loads(row[0]) or 0) if row else 0
        except (TypeError, ValueError):
            current = 0
        db.execute('insert into hash_field (name, field, value) values (?, ?, ?) '
                   'on conflict(name, field) do update set value=excluded.value',
                   (name, field, _dumps(current + amount)))
        return 0 if row else 1


def append(name, field, value):
    with _tx(immediate=True) as db:
        _purge_hash(db, name, time.time())
        row = db.execute('select value from hash_field where name=? and field=?', (name, field)).fetchone()
        current = _loads(row[0]) if row else ''
        db.execute('insert into hash_field (name, field, value) values (?, ?, ?) '
                   'on conflict(name, field) do update set value=excluded.value',
                   (name, field, _dumps((current or '') + value)))
        return 0 if row else 1


def append_event(channel, data):
    global _log_writes
    now = time.time()
    with _tx(immediate=True) as db:
        event_id = db.execute('insert into events (channel, value, created_at) values (?, ?, ?)',
                              (channel, _dumps(data), now)).lastrowid
        with _log_lock:
            _log_writes += 1
            prune = _log_writes % 100 == 0
        if prune:
            db.execute('delete from events where created_at<?', (now - 3600,))
    return event_id


def max_event_id():
    return conn().execute('select coalesce(max(id), 0) from events').fetchone()[0]


def read_events(after_id, limit=100):
    rows = conn().execute('select id, channel, value from events where id>? order by id limit ?',
                          (after_id, limit)).fetchall()
    return [(row[0], row[1], _loads(row[2])) for row in rows]


def append_log(process, level, name, message):
    global _log_writes
    now = time.time()
    with _tx() as db:
        db.execute('insert into logs (created_at, process, level, name, message) values (?, ?, ?, ?, ?)',
                   (now, str(process), str(level), str(name), str(message)))
        with _log_lock:
            _log_writes += 1
            prune = _log_writes % 500 == 0
        if prune:
            row = db.execute('select id from logs order by id desc limit 1 offset 30000').fetchone()
            if row:
                db.execute('delete from logs where id<=?', (row[0],))


def max_log_id():
    return conn().execute('select coalesce(max(id), 0) from logs').fetchone()[0]


def read_logs(after_id, limit=200):
    rows = conn().execute('select id, created_at, process, level, name, message from logs '
                          'where id>? order by id limit ?', (after_id, limit)).fetchall()
    return [dict(row) for row in rows]


def ensure_task_schedule(name, interval_seconds, next_run=None):
    now = time.time()
    with _tx(immediate=True) as db:
        row = db.execute('select interval_seconds from task_schedule where name=?', (name,)).fetchone()
        if row is None:
            db.execute('insert into task_schedule (name, interval_seconds, next_run, updated_at) '
                       'values (?, ?, ?, ?)', (name, interval_seconds, next_run if next_run is not None else now, now))
        elif int(row[0] or 0) != int(interval_seconds):
            db.execute('update task_schedule set interval_seconds=?, next_run=?, updated_at=? where name=?',
                       (interval_seconds, now + interval_seconds, now, name))


def get_task_schedule(name):
    row = conn().execute('select name, interval_seconds, next_run, updated_at from task_schedule where name=?',
                         (name,)).fetchone()
    return dict(row) if row else None


def reserve_due_task(name, now=None):
    now = time.time() if now is None else now
    with _tx(immediate=True) as db:
        row = db.execute('select interval_seconds, next_run from task_schedule where name=?', (name,)).fetchone()
        if row is None or row[1] > now:
            return False
        db.execute('update task_schedule set next_run=?, updated_at=? where name=?',
                   (now + row[0], now, name))
        return True


def next_task_run():
    row = conn().execute('select min(next_run) from task_schedule').fetchone()
    return row[0] if row and row[0] is not None else None


def remove_task_schedule(name):
    with _tx() as db:
        return db.execute('delete from task_schedule where name=?', (name,)).rowcount


def prune_task_schedules(keep):
    keep = list(keep)
    with _tx(immediate=True) as db:
        if not keep:
            return db.execute('delete from task_schedule').rowcount
        marks = ','.join('?' * len(keep))
        return db.execute(f'delete from task_schedule where name not in ({marks})', keep).rowcount
