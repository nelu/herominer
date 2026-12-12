from collections import deque
import threading
import time

from flask_socketio import SocketIO
from flask import request
from werkzeug.serving import make_server

from . import WebServer
from .live_dashboard import LiveDashboard
from ..jobs import task_changed
from ..utils.bus import bus


class SocketIOWebServer(WebServer):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self.socketio = SocketIO(self.app, async_mode='threading')
        self.dashboard = LiveDashboard(self.socketio)

        self._stop_event = threading.Event()
        self._server = None
        self._server_thread = None
        self._recent_logs = deque(maxlen=500)
        self._subscribed = False

        self._register_socketio_handlers()

    def _register_socketio_handlers(self):
        @self.socketio.on('connect')
        def on_connect():
            print("WebSocket client connected")

        @self.socketio.on('disconnect')
        def on_disconnect(reason=None):
            self.dashboard.disconnect(request.sid)
            print("WebSocket client disconnected")

        task_changed.connect(self._on_task_changed, weak=False)

    def _on_task_changed(self, sender, run=None, **kwargs):
        try:
            self.socketio.emit("task_changed", run)
        except Exception as exc:
            print(f"[TaskChanged] Error: {exc}")

    def _on_bus_task_changed(self, _topic, payload):
        self._on_task_changed('bus', run=payload)

    def _on_bus_log(self, _topic, row):
        if self._stop_event.is_set() or not isinstance(row, dict):
            return
        try:
            formatted = (
                f"{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(row['created_at']))} "
                f"[{row['process']}] "
                f"{row['level']} "
                f"[{row['name']}] "
                f"- {row['message']}"
            )
            self._recent_logs.append(formatted)
            self.socketio.emit("log", {"message": formatted})
        except Exception as exc:
            print(f"[LogStreamer] Error: {exc}")

    def start(self, threaded=True):
        self._stop_event.clear()
        self.dashboard.closed = False
        if not self._subscribed:
            bus.subscribe("log.", self._on_bus_log)
            bus.subscribe("task.changed", self._on_bus_task_changed)
            bus.subscribe('event.dashboard_changed', self.dashboard.notify)
            self._subscribed = True

        server = make_server(self.host, self.port, self.app, threaded=True)
        self._server = server

        def run_server():
            print(f"Starting Flask-SocketIO server on {self.host}:{self.port}")
            try:
                server.serve_forever()
            except Exception:
                if not self._stop_event.is_set():
                    raise

        if threaded:
            self._server_thread = threading.Thread(target=run_server, daemon=True)
            self._server_thread.start()
        else:
            run_server()

    def stop(self):
        print("Stopping WebSocket server")
        self._stop_event.set()
        self.dashboard.stop()
        if self._subscribed:
            bus.unsubscribe("log.", self._on_bus_log)
            bus.unsubscribe("task.changed", self._on_bus_task_changed)
            bus.unsubscribe('event.dashboard_changed', self.dashboard.notify)
            self._subscribed = False
        task_changed.disconnect(self._on_task_changed)
        server = getattr(self, "_server", None)
        if server is not None:
            server.shutdown()
        if self._server_thread and self._server_thread.is_alive():
            self._server_thread.join(timeout=5)
        if server is not None:
            server.server_close()
            self._server = None
