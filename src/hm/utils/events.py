"""Event pub/sub and async/sync waiters backed by ZeroMQ + in-memory queues (no SQLite)."""
from __future__ import annotations

import asyncio
from collections import deque
import itertools
import json
import os
import threading
import time
from typing import Any, Callable

from .service import check_shutdown

EVENT_HANDLERS: dict[str, list[Callable[..., Any]]] = {}
_handlers_lock = threading.RLock()
_cursor = None
_cursor_lock = threading.Lock()
_seq = itertools.count(1)
_pending_events: deque[tuple[int, str, Any]] = deque(maxlen=4096)
_waiters_lock = threading.Lock()
_sync_waiters: dict[str, list[tuple[threading.Event, list[Any]]]] = {}
_async_waiters: dict[str, list[tuple[asyncio.AbstractEventLoop, asyncio.Future[Any]]]] = {}


def reset_events() -> None:
    global _cursor
    with _handlers_lock:
        EVENT_HANDLERS.clear()
    with _cursor_lock:
        _cursor = 0
        _pending_events.clear()
    with _waiters_lock:
        _sync_waiters.clear()
        _async_waiters.clear()


def register_event(event_type: str, handler: Callable[..., Any]) -> None:
    with _handlers_lock:
        handlers = EVENT_HANDLERS.setdefault(event_type, [])
        if handler not in handlers:
            handlers.append(handler)


def unregister_event(event_type: str, handler: Callable[..., Any]) -> None:
    with _handlers_lock:
        if event_type in EVENT_HANDLERS:
            EVENT_HANDLERS[event_type] = [h for h in EVENT_HANDLERS[event_type] if h != handler]
            if not EVENT_HANDLERS[event_type]:
                del EVENT_HANDLERS[event_type]


def one_time_handler(event_type: str, handler: Callable[..., Any]) -> Callable[..., Any]:
    def wrapper(*args, **kwargs):
        try:
            return handler(*args, **kwargs)
        finally:
            unregister_event(event_type, wrapper)

    register_event(event_type, wrapper)
    return wrapper


def _dispatch(event_type: str, data: Any) -> None:
    with _handlers_lock:
        handlers = list(EVENT_HANDLERS.get(event_type, ()))
    for handler in handlers:
        try:
            handler(*data) if isinstance(data, (list, tuple)) else handler(data)
        except Exception as err:
            print(f"[events] handler error: {err}")


def _notify_waiters(event_type: str, data: Any) -> None:
    with _waiters_lock:
        sync_list = _sync_waiters.pop(event_type, [])
        async_list = _async_waiters.pop(event_type, [])

    for ev, box in sync_list:
        box.append(data)
        ev.set()

    for loop, fut in async_list:
        def _resolve(f=fut, val=data):
            if not f.done():
                f.set_result(val)
        try:
            loop.call_soon_threadsafe(_resolve)
        except RuntimeError:
            pass


def poll_event(event_type: str, handler: Callable[..., Any] | None = None) -> Any:
    with _cursor_lock:
        for idx, (event_id, channel, data) in enumerate(_pending_events):
            if channel == event_type:
                del _pending_events[idx]
                break
        else:
            return None
    if handler:
        _dispatch(channel, data)
    return data


def on_event(event_type: str, handler: Callable[..., Any] | None = None, timeout: float | None = None) -> Any:
    """Wait synchronously without polling until an event of ``event_type`` arrives."""
    ev = threading.Event()
    box: list[Any] = []
    with _waiters_lock:
        _sync_waiters.setdefault(event_type, []).append((ev, box))

    signaled = ev.wait(timeout=timeout)
    if not signaled:
        with _waiters_lock:
            waiters = _sync_waiters.get(event_type, [])
            _sync_waiters[event_type] = [(e, b) for e, b in waiters if e is not ev]
            if not _sync_waiters[event_type]:
                del _sync_waiters[event_type]
        return None

    data = box[0] if box else None
    if handler:
        _dispatch(event_type, data)
    return data


async def async_on_event(event_type: str, timeout: float | None = None) -> Any:
    """Await the next event of ``event_type`` on the active asyncio loop."""
    loop = asyncio.get_running_loop()
    fut: asyncio.Future[Any] = loop.create_future()
    with _waiters_lock:
        _async_waiters.setdefault(event_type, []).append((loop, fut))
    try:
        return await asyncio.wait_for(fut, timeout=timeout)
    except asyncio.TimeoutError:
        with _waiters_lock:
            waiters = _async_waiters.get(event_type, [])
            _async_waiters[event_type] = [(l, f) for l, f in waiters if f is not fut]
            if not _async_waiters[event_type]:
                del _async_waiters[event_type]
        return None


def run_handle_events() -> None:
    global _cursor
    batch: list[tuple[int, str, Any]] = []
    with _cursor_lock:
        while _pending_events:
            batch.append(_pending_events.popleft())
        if batch:
            _cursor = batch[-1][0]

    for _, channel, data in batch:
        _dispatch(channel, data)

    check_shutdown()


def ingest_remote_event(_topic: str, payload: Any) -> None:
    if not isinstance(payload, dict):
        return
    if payload.get("pid") == os.getpid():
        return
    event_type = payload.get("type")
    if not event_type:
        return
    data = payload.get("data")
    event_id = next(_seq)
    with _cursor_lock:
        _pending_events.append((event_id, event_type, data))
    _notify_waiters(event_type, data)


def publish_event(event_type: str, data: Any) -> int:
    event_id = next(_seq)
    with _cursor_lock:
        _pending_events.append((event_id, event_type, data))
    _notify_waiters(event_type, data)

    envelope = {"id": event_id, "pid": os.getpid(), "type": event_type, "data": data}
    from ..config.opts import CONF
    child_ep = CONF.logging.ingest_endpoint
    if child_ep:
        try:
            import zmq
            from .bus import make_child_publisher
            ctx, sock = make_child_publisher(child_ep)
            try:
                sock.send_multipart(
                    [f"event.{event_type}".encode("utf-8"),
                     json.dumps(envelope).encode("utf-8")],
                    flags=zmq.NOBLOCK,
                )
            finally:
                sock.close(linger=0)
                ctx.term()
        except Exception:
            pass
    else:
        from .bus import bus
        if bus.running:
            bus.publish(f"event.{event_type}", envelope)

    return event_id
