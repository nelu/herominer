"""One server-side observer for all dashboard viewers; no browser polling."""
import threading
import time

from flask import request
from flask_socketio import join_room, leave_room
from psutil import Error as ProcessError

from ..driver.control import DriverControl
from .dashboard import player_snapshot


class LiveDashboard:
    room = 'dashboard'

    def __init__(self, socketio):
        self.io = socketio
        self.control = DriverControl()
        self.clients = set()
        self.lock = threading.RLock()
        self.changed = threading.Event()
        self.observer = None
        self.closed = False
        self.last = {}
        self.io.on_event('dashboard_subscribe', self.subscribe)
        self.io.on_event('dashboard_unsubscribe', self.unsubscribe)
        self.io.on_event('driver_command', self.command)

    def subscribe(self):
        with self.lock:
            if self.closed:
                return
            join_room(self.room)
            self.clients.add(request.sid)
            self.publish('driver_status', self.control.snapshot(), request.sid)
            self.publish('dashboard_status', player_snapshot(), request.sid)
            if self.observer is None:
                self.observer = self.io.start_background_task(self.observe)

    def disconnect(self, sid):
        with self.lock:
            self.clients.discard(sid)
            if not self.clients:
                self.changed.set()

    def unsubscribe(self):
        with self.lock:
            leave_room(self.room)
            self.disconnect(request.sid)

    def notify(self, _topic=None, _data=None):
        self.changed.set()

    def publish(self, event, data, sid=None):
        if self.last.get(event) != data:
            self.io.emit(event, data, to=self.room)
            self.last[event] = data
        elif sid:
            self.io.emit(event, data, to=sid)

    def observe(self):
        reconcile = 0
        try:
            while True:
                with self.lock:
                    if not self.clients or self.closed:
                        self.observer = None
                        return
                    dirty = self.changed.is_set()
                    self.changed.clear()
                    self.publish('driver_status', self.control.snapshot())
                    if dirty or time.monotonic() >= reconcile:
                        self.publish('dashboard_status', player_snapshot())
                        reconcile = time.monotonic() + 15
                self.changed.wait(1)
        finally:
            with self.lock:
                if self.observer is threading.current_thread():
                    self.observer = None

    def command(self, data=None):
        with self.lock:
            if self.closed or request.sid not in self.clients or not isinstance(data, dict):
                return {'ok': False, 'error': 'Invalid dashboard command'}
            name, action = data.get('driver'), data.get('action')
            try:
                expected = self.control.reserve(name, action)
            except (ValueError, OSError, RuntimeError, ProcessError) as exc:
                return {'ok': False, 'error': str(exc)}
            self.publish('driver_status', self.control.snapshot())
            self.io.start_background_task(self.run_command, name, action, expected)
            return {'ok': True}

    def run_command(self, name, action, expected):
        self.control.execute(name, action, expected)
        self.notify()

    def stop(self):
        with self.lock:
            self.closed = True
            self.clients.clear()
            self.changed.set()
            observer = self.observer
        if observer is not None and observer is not threading.current_thread():
            observer.join()
