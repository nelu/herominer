"""In-process and local-TCP ZeroMQ + asyncio event bus.

Intra-daemon threads communicate over ``inproc://`` (using thread-local PUSH
sockets into a central async PULL->PUB broker so slow-joiner PUB drops never
occur). Cross-process participants on Windows (spawned Selenium workers and
CLI commands) connect over ``tcp://127.0.0.1:<port>``.
"""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import threading
import time
from typing import Any, Awaitable, Callable
import weakref
from uuid import uuid4

import zmq
import zmq.asyncio

from ..config.opts import CONF

INPROC_INGEST = "inproc://hm.bus.ingest"
INPROC_PUB = "inproc://hm.bus.pub"


def _make_loop() -> asyncio.AbstractEventLoop:
    if os.name == "nt" and hasattr(asyncio, "SelectorEventLoop"):
        return asyncio.SelectorEventLoop()
    return asyncio.new_event_loop()


class BusError(Exception):
    pass


class MessageBus:
    """Thread-safe coordinator hosting an asyncio SelectorEventLoop and ZMQ broker."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._local = threading.local()
        self._local_sockets: list[tuple[int, zmq.Socket]] = []
        self._ctx: zmq.Context | None = None
        self._actx: zmq.asyncio.Context | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._stop_requested = False
        self._running = False
        self._bind_tcp = False

        self._ctrl_endpoint: str | None = None
        self._pub_endpoint: str | None = None
        self._ingest_endpoint: str | None = None

        # topic_prefix -> list of callables (sync or async)
        self._subscribers: dict[str, list[Callable[[str, Any], Any]]] = {}
        self._sub_lock = threading.RLock()

        # command_name -> async/sync handler(payload) -> dict
        self._rpc_handlers: dict[str, Callable[[dict[str, Any]], Any]] = {}

        # Shutdown RPC acknowledgement ordering: the lifecycle waits for the
        # reply to be written before it stops the bus.
        self._shutdown_requested = threading.Event()
        self._shutdown_reply_sent = threading.Event()
        self._shutdown_receipts: set[tuple[bytes, str]] = set()
        self._shutdown_lock = threading.Lock()
        self._startup_error = None
        self.on_failure = None

        # async coroutines started on the bus loop
        self._background_tasks: set[asyncio.Task[Any]] = set()
        self._pending_coros: list[Callable[[], Awaitable[Any]]] = []

    @property
    def running(self) -> bool:
        return self._running

    @property
    def loop(self) -> asyncio.AbstractEventLoop | None:
        return self._loop

    @property
    def endpoints(self) -> dict[str, str | None]:
        return {
            "inproc_ingest": INPROC_INGEST,
            "inproc_pub": INPROC_PUB,
            "ctrl": self._ctrl_endpoint,
            "pub": self._pub_endpoint,
            "ingest": self._ingest_endpoint,
        }

    def context(self) -> zmq.Context:
        with self._lock:
            if self._ctx is None or self._ctx.closed:
                self._ctx = zmq.Context(io_threads=1)
                self._ctx.setsockopt(zmq.LINGER, 0)
            return self._ctx

    def async_context(self) -> zmq.asyncio.Context:
        with self._lock:
            ctx = self.context()
            if self._actx is None or self._actx.closed:
                self._actx = zmq.asyncio.Context.shadow(ctx)
            return self._actx

    def start(self, *, bind_tcp: bool = False, write_endpoint_file: bool = False) -> "MessageBus":
        with self._lock:
            if self._running:
                if bind_tcp and not self._bind_tcp:
                    # Restart with TCP bindings if requested by daemon startup
                    self.stop()
                else:
                    return self

            self._stop_requested = False
            self._bind_tcp = bind_tcp
            self._ready.clear()
            self._startup_error = None
            self._shutdown_requested.clear()
            self._shutdown_reply_sent.clear()
            self._shutdown_receipts.clear()
            self.context()
            self.async_context()

            self._thread = threading.Thread(
                target=self._run_loop_thread,
                args=(bind_tcp, write_endpoint_file),
                name="hm-bus-loop",
                daemon=True,
            )
            self._thread.start()

        if not self._ready.wait(timeout=5):
            raise BusError("Timed out waiting for ZeroMQ asyncio bus to start")
        if self._startup_error is not None:
            raise BusError(f"ZeroMQ bus startup failed: {self._startup_error}") from self._startup_error
        return self

    def ensure_started(self) -> "MessageBus":
        if self._stop_requested:
            raise BusError("Bus is stopping; only its owner may explicitly restart it")
        if not self._running:
            return self.start(bind_tcp=False, write_endpoint_file=False)
        return self

    def _run_loop_thread(self, bind_tcp: bool, write_endpoint_file: bool) -> None:
        loop = _make_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        try:
            loop.run_until_complete(self._serve(bind_tcp, write_endpoint_file))
        except BaseException as exc:
            self._startup_error = exc
            self._ready.set()
            if self.on_failure:
                self.on_failure("bus", exc)
        finally:
            try:
                pending = asyncio.all_tasks(loop)
                for task in pending:
                    task.cancel()
                if pending:
                    loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
                loop.run_until_complete(loop.shutdown_asyncgens())
            except Exception:
                pass
            loop.close()
            self._loop = None
            self._running = False

    async def _serve(self, bind_tcp: bool, write_endpoint_file: bool) -> None:
        actx = self.async_context()
        ingest = actx.socket(zmq.PULL)
        pub = actx.socket(zmq.PUB)
        ctrl = None
        tasks = []
        try:
            ingest.setsockopt(zmq.LINGER, 0)
            ingest.setsockopt(zmq.RCVHWM, 10000)
            ingest.bind(INPROC_INGEST)
            pub.setsockopt(zmq.LINGER, 0)
            pub.setsockopt(zmq.SNDHWM, 10000)
            pub.bind(INPROC_PUB)
            if bind_tcp:
                host = CONF['bus_host']
                ingest.bind(f"tcp://{host}:{CONF['bus_log_port']}")
                pub.bind(f"tcp://{host}:{CONF['bus_pub_port']}")
                ctrl = actx.socket(zmq.ROUTER)
                ctrl.setsockopt(zmq.LINGER, 0)
                ctrl.bind(f"tcp://{host}:{CONF['bus_ctrl_port']}")
                self._ingest_endpoint = self._extract_tcp_endpoint(ingest, host)
                self._pub_endpoint = self._extract_tcp_endpoint(pub, host)
                self._ctrl_endpoint = self._extract_tcp_endpoint(ctrl, host)
                if write_endpoint_file:
                    self._write_endpoint_file()
            self._stop_event = asyncio.Event()
            if self._stop_requested:
                self._stop_event.set()
            self._running = True
            self._ready.set()
            for factory in self._pending_coros:
                self._spawn_task(factory())
            self._pending_coros.clear()
            tasks = [asyncio.create_task(self._pump_ingest(ingest, pub), name="bus-ingest")]
            if ctrl is not None:
                tasks.append(asyncio.create_task(self._pump_ctrl(ctrl), name="bus-ctrl"))
            stop = asyncio.create_task(self._stop_event.wait())
            tasks.append(stop)
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            if stop not in done:
                for task in done:
                    task.result()
                raise BusError("Bus pump exited unexpectedly")
        finally:
            for t in tasks:
                t.cancel()
            for t in list(self._background_tasks):
                t.cancel()
            await asyncio.gather(*tasks, *self._background_tasks, return_exceptions=True)
            self._background_tasks.clear()
            ingest.close(linger=0)
            pub.close(linger=0)
            if ctrl is not None:
                # send_control confirms receipt before teardown. Legacy clients
                # still get a bounded drain rather than an arbitrary sleep.
                ctrl.close(linger=1000)
            if write_endpoint_file:
                self._remove_endpoint_file()

    @staticmethod
    def _extract_tcp_endpoint(sock: zmq.Socket, host: str) -> str:
        endpoint = sock.getsockopt_string(zmq.LAST_ENDPOINT)
        if endpoint:
            return endpoint
        return f"tcp://{host}:0"

    def _endpoint_path(self) -> Path:
        return Path(CONF.paths.profile_dir) / "bus.json"

    def _write_endpoint_file(self) -> None:
        path = self._endpoint_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({
            "pid": os.getpid(),
            "ctrl": self._ctrl_endpoint,
            "pub": self._pub_endpoint,
            "ingest": self._ingest_endpoint,
        }), encoding="utf-8")
        tmp.replace(path)

    def _remove_endpoint_file(self) -> None:
        try:
            path = self._endpoint_path()
            if path.is_file():
                data = json.loads(path.read_text(encoding="utf-8"))
                if data.get("pid") == os.getpid():
                    path.unlink(missing_ok=True)
        except Exception:
            pass

    async def _pump_ingest(self, ingest: zmq.asyncio.Socket, pub: zmq.asyncio.Socket) -> None:
        while True:
            frames = await ingest.recv_multipart()
            if len(frames) < 2:
                continue
            topic_b, payload_b = frames[0], frames[1]
            await pub.send_multipart([topic_b, payload_b])
            topic = topic_b.decode("utf-8", errors="replace")
            try:
                payload = json.loads(payload_b.decode("utf-8"))
            except Exception:
                payload = payload_b.decode("utf-8", errors="replace")
            self._dispatch_local(topic, payload)

    async def _pump_ctrl(self, ctrl: zmq.asyncio.Socket) -> None:
        while True:
            frames = await ctrl.recv_multipart()
            if len(frames) < 3:
                continue
            identity, empty, body = frames[0], frames[1], frames[2]
            cmd = None
            receipt = None
            try:
                req = json.loads(body.decode("utf-8"))
                cmd = req.get("cmd")
                handler = self._rpc_handlers.get(cmd)
                if cmd == "shutdown_received":
                    token = (req.get("args") or {}).get("token")
                    if not isinstance(token, str):
                        raise ValueError("Invalid shutdown receipt")
                    receipt = (identity, token)
                    resp = {"ok": True, "result": True}
                elif handler is None:
                    resp = {"ok": False, "error": f"unknown_command:{cmd}"}
                else:
                    if cmd == "shutdown":
                        token = req.get("shutdown_token")
                        if token is not None and not isinstance(token, str):
                            raise ValueError("Invalid shutdown token")
                        with self._shutdown_lock:
                            self.mark_shutdown_requested()
                            if token:
                                self._shutdown_receipts.add((identity, token))
                    out = handler(req.get("args") or {})
                    if asyncio.iscoroutine(out):
                        out = await out
                    resp = {"ok": True, "result": out}
            except Exception as exc:
                resp = {"ok": False, "error": str(exc)}
            await ctrl.send_multipart([identity, empty, json.dumps(resp).encode("utf-8")])
            if cmd in ("shutdown", "shutdown_received"):
                with self._shutdown_lock:
                    if receipt:
                        self._shutdown_receipts.discard(receipt)
                    if not self._shutdown_receipts:
                        self._shutdown_reply_sent.set()

    def _dispatch_local(self, topic: str, payload: Any) -> None:
        with self._sub_lock:
            matches: list[Callable[[str, Any], Any]] = []
            for prefix, handlers in self._subscribers.items():
                if topic == prefix or topic.startswith(prefix):
                    matches.extend(handlers)
        for fn in matches:
            try:
                res = fn(topic, payload)
                if asyncio.iscoroutine(res):
                    self._spawn_task(res)
            except Exception:
                pass

    def _spawn_task(self, coro: Awaitable[Any]) -> asyncio.Task[Any]:
        task = asyncio.ensure_future(coro)
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)
        return task

    def run_coroutine(self, coro_factory: Callable[[], Awaitable[Any]]) -> None:
        """Schedule a background coroutine on the bus loop (immediately or upon start)."""
        with self._lock:
            if self._running and self._loop is not None:
                self._loop.call_soon_threadsafe(lambda: self._spawn_task(coro_factory()))
            else:
                self._pending_coros.append(coro_factory)

    def submit_coroutine(self, coro: Awaitable[Any]):
        """Submit a coroutine to the bus loop and return a concurrent.futures.Future."""
        self.ensure_started()
        if self._loop is None:
            raise BusError("Bus loop not available")
        return asyncio.run_coroutine_threadsafe(coro, self._loop)

    def subscribe(self, prefix: str, handler: Callable[[str, Any], Any]) -> None:
        with self._sub_lock:
            handlers = self._subscribers.setdefault(prefix, [])
            if handler not in handlers:
                handlers.append(handler)

    def unsubscribe(self, prefix: str, handler: Callable[[str, Any], Any]) -> None:
        with self._sub_lock:
            handlers = self._subscribers.get(prefix)
            if not handlers:
                return
            self._subscribers[prefix] = [h for h in handlers if h != handler]
            if not self._subscribers[prefix]:
                del self._subscribers[prefix]

    def register_rpc(self, cmd: str, handler: Callable[[dict[str, Any]], Any]) -> None:
        self._rpc_handlers[cmd] = handler

    def _get_thread_push(self) -> zmq.Socket:
        sock: zmq.Socket | None = getattr(self._local, "push_sock", None)
        sock_ctx_id: int | None = getattr(self._local, "push_ctx_id", None)
        ctx = self.context()
        if sock is None or sock.closed or sock_ctx_id != id(ctx):
            sock = ctx.socket(zmq.PUSH)
            sock.setsockopt(zmq.LINGER, 0)
            sock.setsockopt(zmq.SNDHWM, 10000)
            sock.connect(INPROC_INGEST)
            self._local.push_sock = sock
            self._local.push_ctx_id = id(ctx)
            with self._lock:
                self._local_sockets.append((threading.get_ident(), sock))
        return sock

    def publish(self, topic: str, payload: Any = None) -> bool:
        """Publish an event from any thread without blocking."""
        if self._stop_requested:
            return False
        self.ensure_started()
        sock = self._get_thread_push()
        body = json.dumps(payload).encode("utf-8")
        try:
            sock.send_multipart([topic.encode("utf-8"), body], flags=zmq.NOBLOCK)
            return True
        except zmq.Again:
            return False

    def close_thread_socket(self) -> None:
        sock: zmq.Socket | None = getattr(self._local, "push_sock", None)
        if sock is not None and not sock.closed:
            sock.close(linger=0)
        self._local.push_sock = None
        self._local.push_ctx_id = None

    def stop(self, timeout: float = 5.0) -> bool:
        with self._lock:
            self._stop_requested = True
            loop = self._loop
            thread = self._thread
            stop_ev = getattr(self, "_stop_event", None)
            if self._running and loop is not None and stop_ev is not None:
                try:
                    loop.call_soon_threadsafe(stop_ev.set)
                except RuntimeError:
                    pass

        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=max(0.0, timeout))
            if thread.is_alive():
                return False

        with self._lock:
            for _, sock in self._local_sockets:
                try:
                    if not sock.closed:
                        sock.close(linger=0)
                except Exception:
                    pass
            self._local_sockets.clear()
            self._local = threading.local()
            self._thread = None
            self._loop = None
            self._running = False
            self._bind_tcp = False
            self._ctrl_endpoint = None
            self._pub_endpoint = None
            self._ingest_endpoint = None
            self._actx = None
            if self._ctx is not None and not self._ctx.closed:
                try:
                    self._ctx.destroy(linger=0)
                except Exception:
                    pass
            self._ctx = None
        return True

    def mark_shutdown_requested(self) -> None:
        """Record that a shutdown RPC is being handled."""
        self._shutdown_requested.set()
        self._shutdown_reply_sent.clear()

    def wait_shutdown_reply(self, timeout: float | None = None) -> bool:
        """Wait until the shutdown RPC reply has been written to the client."""
        if not self._shutdown_requested.is_set():
            return True
        return self._shutdown_reply_sent.wait(timeout)

    def reset_for_tests(self) -> None:
        self.stop()
        with self._sub_lock:
            self._subscribers.clear()
        self._rpc_handlers.clear()
        self._pending_coros.clear()
        self._stop_requested = False
        self._shutdown_requested.clear()
        self._shutdown_reply_sent.clear()
        self._shutdown_receipts.clear()
        self.on_failure = None


bus = MessageBus()


def read_daemon_endpoints() -> dict[str, Any] | None:
    path = Path(CONF.paths.profile_dir) / "bus.json"
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def send_control(cmd: str, args: dict[str, Any] | None = None,
                 endpoint: str | None = None, timeout_ms: int = 2000) -> dict[str, Any] | None:
    """Send a synchronous ZeroMQ REQ control command to a running daemon."""
    if endpoint is None:
        info = read_daemon_endpoints()
        endpoint = info.get("ctrl") if info else None
    if not endpoint:
        return None
    ctx = zmq.Context()
    sock = ctx.socket(zmq.REQ)
    sock.setsockopt(zmq.LINGER, 0)
    sock.setsockopt(zmq.RCVTIMEO, timeout_ms)
    sock.setsockopt(zmq.SNDTIMEO, timeout_ms)
    try:
        sock.connect(endpoint)
        request = {"cmd": cmd, "args": args or {}}
        if cmd == "shutdown":
            request["shutdown_token"] = uuid4().hex
        sock.send(json.dumps(request).encode("utf-8"))
        raw = sock.recv()
        response = json.loads(raw.decode("utf-8"))
        if cmd == "shutdown":
            # Confirm actual receipt on the same connection. The public shutdown
            # response stays unchanged; old servers may reject this extra RPC.
            try:
                sock.send_json({"cmd": "shutdown_received",
                                "args": {"token": request["shutdown_token"]}})
                sock.recv()
            except zmq.ZMQError:
                pass
        return response
    except zmq.ZMQError:
        return None
    finally:
        sock.close(linger=0)
        ctx.term()


def make_child_publisher(endpoint: str) -> tuple[zmq.Context, zmq.Socket]:
    """Create a PUSH socket from a child process into the daemon's TCP ingest."""
    ctx = zmq.Context(io_threads=1)
    sock = ctx.socket(zmq.PUSH)
    sock.setsockopt(zmq.LINGER, 0)
    sock.setsockopt(zmq.SNDHWM, 5000)
    sock.connect(endpoint)
    return ctx, sock
