from collections import deque
import threading
import time

from flask_socketio import SocketIO, join_room, leave_room
from flask import request
from werkzeug.serving import make_server

from .server import WebServer
from .live_dashboard import LiveDashboard
from .tasks.routes import task_snapshot
from ..config.runtime import JSON_GROUP, config_manager
from ..config.signals import config_changed
from ..jobs import task_changed
from ..utils.bus import bus


class SocketIOWebServer(WebServer):
    _task_room = 'scheduled-tasks'
    _config_room = 'configuration'

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self.socketio = SocketIO(self.app, async_mode='threading')
        self.dashboard = LiveDashboard(self.socketio)

        self._stop_event = threading.Event()
        self._server = None
        self._server_thread = None
        self._recent_logs = deque(maxlen=500)
        self._subscribed = False
        self._lifecycle_lock = threading.RLock()
        self._closed = False
        self._task_lock = threading.Lock()
        self._task_clients = set()
        self._config_lock = threading.Lock()
        self._config_clients = set()
        self.on_failure = None

        self._register_socketio_handlers()

    def _register_socketio_handlers(self):
        @self.socketio.on('connect')
        def on_connect():
            print("WebSocket client connected")

        @self.socketio.on('tasks_subscribe')
        def on_tasks_subscribe():
            with self._task_lock:
                if self._stop_event.is_set():
                    return
                join_room(self._task_room)
                self._task_clients.add(request.sid)
                self.socketio.emit('tasks_snapshot', task_snapshot(), to=request.sid)

        @self.socketio.on('tasks_unsubscribe')
        def on_tasks_unsubscribe():
            with self._task_lock:
                leave_room(self._task_room)
                self._task_clients.discard(request.sid)

        @self.socketio.on('configuration_subscribe')
        def on_configuration_subscribe():
            with self._config_lock:
                if self._stop_event.is_set():
                    return
                join_room(self._config_room)
                self._config_clients.add(request.sid)
                self.socketio.emit('configuration_snapshot', config_manager.describe(), to=request.sid)

        @self.socketio.on('configuration_unsubscribe')
        def on_configuration_unsubscribe():
            with self._config_lock:
                leave_room(self._config_room)
                self._config_clients.discard(request.sid)

        @self.socketio.on('disconnect')
        def on_disconnect(reason=None):
            self.dashboard.disconnect(request.sid)
            with self._task_lock:
                self._task_clients.discard(request.sid)
            with self._config_lock:
                self._config_clients.discard(request.sid)
            print("WebSocket client disconnected")

        task_changed.connect(self._on_task_changed, weak=False)
        config_changed.connect(self._on_config_changed, weak=False)

    def _on_config_changed(self, _sender, changes=(), **_kwargs):
        with self._config_lock:
            if not self._config_clients or self._stop_event.is_set():
                return
            self.socketio.emit('configuration_snapshot', config_manager.describe(), to=self._config_room)
            if any(change.get('group') == JSON_GROUP for change in changes):
                self.socketio.emit('configuration_files_changed', to=self._config_room)

    def _on_task_changed(self, _sender, **_kwargs):
        with self._task_lock:
            if not self._task_clients or self._stop_event.is_set():
                return
            self.socketio.emit('tasks_snapshot', task_snapshot(), to=self._task_room)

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
        with self._lifecycle_lock:
            if self._closed:
                raise RuntimeError("A stopped web server cannot be restarted; create a new instance")
            if self._server is not None:
                return
            self._start()
        if not threaded and self._server_thread is not None:
            self._server_thread.join()

    def _start(self):
        self._stop_event.clear()
        self.dashboard.closed = False
        if not self._subscribed:
            bus.subscribe("log.", self._on_bus_log)
            bus.subscribe('event.dashboard_changed', self.dashboard.notify)
            self._subscribed = True

        server = make_server(self.host, self.port, self.app, threaded=True)
        self._server = server

        def run_server():
            print(f"Starting Flask-SocketIO server on {self.host}:{self.port}")
            try:
                server.serve_forever()
                if not self._stop_event.is_set() and self.on_failure:
                    self.on_failure("web", RuntimeError("Web server exited unexpectedly"))
            except BaseException as exc:
                if not self._stop_event.is_set():
                    if self.on_failure:
                        self.on_failure("web", exc)
                    else:
                        raise

        self._server_thread = threading.Thread(target=run_server, daemon=True)
        self._server_thread.start()

    def stop(self):
        with self._lifecycle_lock:
            if self._closed:
                return
            self._closed = True
            self._stop()

    def _stop(self):
        print("Stopping WebSocket server")
        self._stop_event.set()
        # Stop accepting connections before waiting on application observers.
        server = self._server
        if server is not None:
            server.shutdown()
        self.dashboard.stop()
        manager = self.socketio.server.manager
        for sid, _ in list(manager.get_participants('/', None)):
            self.socketio.server.disconnect(sid, namespace='/')
        # Engine.IO's disconnect() defaults to queue.join(), which waits forever
        # for a polling client that has already gone away. Close its sockets
        # without waiting for client reads, then let disconnect remove them.
        # This small adapter is verified against the pinned Engine.IO release.
        engineio = self.socketio.server.eio
        for connection in list(engineio.sockets.values()):
            connection.close(wait=False, reason=engineio.reason.SERVER_DISCONNECT)
        engineio.disconnect()
        self.socketio.server.shutdown()
        if self._subscribed:
            bus.unsubscribe("log.", self._on_bus_log)
            bus.unsubscribe('event.dashboard_changed', self.dashboard.notify)
            self._subscribed = False
        task_changed.disconnect(self._on_task_changed)
        config_changed.disconnect(self._on_config_changed)
        if self._server_thread and self._server_thread.is_alive():
            self._server_thread.join()
        if server is not None:
            server.server_close()
            self._server = None
