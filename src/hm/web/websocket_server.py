import threading
import time

from flask_socketio import SocketIO

from . import WebServer
from ..jobs import task_changed
from ..utils import store


class SocketIOWebServer(WebServer):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self.socketio = SocketIO(self.app, async_mode='threading')

        self._stop_event = threading.Event()
        self._stream_thread = threading.Thread(target=self._stream_logs, daemon=True)
        self._server_thread = None

        self._register_socketio_handlers()

    def _register_socketio_handlers(self):
        @self.socketio.on('connect')
        def on_connect():
            print("WebSocket client connected")

        @self.socketio.on('disconnect')
        def on_disconnect():
            print("WebSocket client disconnected")

        task_changed.connect(self._on_task_changed, weak=False)

    def _on_task_changed(self, sender, run=None, **kwargs):
        try:
            self.socketio.emit("task_changed", run)
        except Exception as exc:
            print(f"[TaskChanged] Error: {exc}")

    def _stream_logs(self):
        last_id = store.max_log_id()
        while not self._stop_event.is_set():
            try:
                rows = store.read_logs(last_id)
                for row in rows:
                    last_id = row['id']
                    formatted = (
                        f"{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(row['created_at']))} "
                        f"[{row['process']}] "
                        f"{row['level']} "
                        f"[{row['name']}] "
                        f"- {row['message']}"
                    )
                    self.socketio.emit("log", {"message": formatted})
            except Exception as exc:
                print(f"[LogStreamer] Error: {exc}")

            self._stop_event.wait(0.5)

    def start(self, threaded=True):
        if not self._stream_thread.is_alive():
            self._stream_thread.start()

        def run_server():
            print(f"Starting Flask-SocketIO server on {self.host}:{self.port}")
            self.socketio.run(self.app, host=self.host, port=self.port, debug=self.debug, allow_unsafe_werkzeug=True)

        if threaded:
            self._server_thread = threading.Thread(target=run_server, daemon=True)
            self._server_thread.start()
        else:
            run_server()

    def stop(self):
        print("Stopping WebSocket server")
        self._stop_event.set()
        task_changed.disconnect(self._on_task_changed)
        if self._server_thread and self._server_thread.is_alive():
            self._server_thread.join(timeout=5)
