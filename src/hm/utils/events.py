import threading
import time

from . import store
from .service import check_shutdown

EVENT_HANDLERS = {}
_handlers_lock = threading.RLock()
_cursor = None
_cursor_lock = threading.Lock()


def _ensure_subscription():
    global _cursor
    with _cursor_lock:
        if _cursor is None:
            _cursor = store.max_event_id()
        return _cursor


def _advance(after_id):
    with _cursor_lock:
        global _cursor
        if _cursor is None or after_id > _cursor:
            _cursor = after_id


def register_event(event_type, handler):
    _ensure_subscription()
    with _handlers_lock:
        handlers = EVENT_HANDLERS.setdefault(event_type, [])
        if handler not in handlers:
            handlers.append(handler)


def unregister_event(event_type, handler):
    with _handlers_lock:
        if event_type in EVENT_HANDLERS:
            EVENT_HANDLERS[event_type] = [h for h in EVENT_HANDLERS[event_type] if h != handler]
            if not EVENT_HANDLERS[event_type]:
                del EVENT_HANDLERS[event_type]


def one_time_handler(event_type, handler):
    def wrapper(data):
        try:
            handler(data)
        finally:
            unregister_event(event_type, wrapper)
    register_event(event_type, wrapper)
    return wrapper


def _dispatch(event_type, data):
    with _handlers_lock:
        handlers = list(EVENT_HANDLERS.get(event_type, ()))
    for handler in handlers:
        try:
            handler(*data) if isinstance(data, (list, tuple)) else handler(data)
        except Exception as err:
            print(f"[events] handler error: {err}")


def poll_event(event_type, handler=None):
    after = _ensure_subscription()
    rows = store.read_events(after, 1)
    if not rows:
        return None
    event_id, channel, data = rows[0]
    _advance(event_id)
    if channel == event_type:
        handler and _dispatch(channel, data)
        return data
    return None


def on_event(event_type, handler=None, timeout=None):
    after = store.max_event_id()
    start_time = time.time()

    while True:
        rows = store.read_events(after, 100)
        for event_id, channel, data in rows:
            after = event_id
            if channel == event_type:
                handler and _dispatch(channel, data)
                return data

        if timeout and (time.time() - start_time) > timeout:
            return None

        time.sleep(0.1)


def run_handle_events():
    _ensure_subscription()
    after = _cursor or 0
    rows = store.read_events(after, 100)
    for event_id, channel, data in rows:
        _advance(event_id)
        _dispatch(channel, data)

    check_shutdown()


def publish_event(event_type, data):
    return store.append_event(event_type, data)
