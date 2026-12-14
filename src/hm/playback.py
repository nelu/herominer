"""One local Macro Recorder playback coordinated in memory + ZeroMQ (no SQLite)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import secrets
import shutil
import threading
import time
from typing import Any

import zmq

from .config.opts import CONF
from .utils.bus import bus


class CallbackError(Exception):
    def __init__(self, code, status=400):
        super().__init__(code)
        self.code, self.status = code, status


class _PlaybackState:
    def __init__(self, root: Path, token: str, deadline: float):
        self.root = root
        self.token = token
        self.state = "reserved"
        self.deadline = deadline
        self.calls: dict[str, list[Any]] = {}  # call_id -> [signature, reply, in_flight]
        self.result: Any = None
        self.done_event = threading.Event()


class PlaybackCoordinator:
    """In-memory single-playback state machine with ZeroMQ REP bridge for child HTTP processes."""

    def __init__(self) -> None:
        self._cond = threading.Condition(threading.RLock())
        self._delivery_lock = threading.RLock()
        self._by_root: dict[Path, _PlaybackState] = {}
        self._rpc_thread: threading.Thread | None = None
        self._rpc_stop = threading.Event()
        self._rpc_addr: str | None = None

    @staticmethod
    def _root_key() -> Path:
        return Path(CONF.paths.input_http_dir).resolve()

    def _endpoint_file(self, root: Path | None = None) -> Path:
        return (root or self._root_key()) / "playback.endpoint"

    def _ensure_rpc_server(self, root: Path) -> str:
        with self._cond:
            if self._rpc_thread is None or not self._rpc_thread.is_alive() or not self._rpc_addr:
                self._rpc_stop.clear()
                ready = threading.Event()
                addr_box: list[str] = []

                def serve():
                    ctx = zmq.Context(io_threads=1)
                    sock = ctx.socket(zmq.REP)
                    sock.setsockopt(zmq.LINGER, 0)
                    sock.setsockopt(zmq.RCVTIMEO, 200)
                    sock.bind(f"tcp://{CONF['bus_host']}:0")
                    addr_box.append(sock.getsockopt_string(zmq.LAST_ENDPOINT))
                    ready.set()
                    try:
                        while not self._rpc_stop.is_set():
                            try:
                                raw = sock.recv()
                            except zmq.Again:
                                continue
                            except zmq.ZMQError:
                                break
                            try:
                                req = json.loads(raw.decode("utf-8"))
                                resp = self._handle_rpc(req)
                            except CallbackError as exc:
                                resp = {"ok": False, "code": exc.code, "status": exc.status}
                            except Exception as exc:
                                resp = {"ok": False, "code": str(exc), "status": 500}
                            try:
                                sock.send(json.dumps(resp).encode("utf-8"))
                            except zmq.ZMQError:
                                break
                    finally:
                        sock.close(linger=0)
                        ctx.term()

                self._rpc_thread = threading.Thread(target=serve, name="hm-playback-rpc", daemon=True)
                self._rpc_thread.start()
                ready.wait(timeout=5)
                self._rpc_addr = addr_box[0] if addr_box else None

            if self._rpc_addr:
                self._write_endpoint_file(root, self._rpc_addr)
            return self._rpc_addr or ""

    def _write_endpoint_file(self, root: Path, addr: str) -> None:
        ep_file = self._endpoint_file(root)
        ep_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = ep_file.with_suffix(".tmp")
        tmp.write_text(json.dumps({"pid": os.getpid(), "addr": addr}), encoding="utf-8")
        tmp.replace(ep_file)

    def _remove_endpoint_file(self, root: Path) -> None:
        try:
            ep_file = self._endpoint_file(root)
            if ep_file.is_file():
                data = json.loads(ep_file.read_text(encoding="utf-8"))
                if data.get("pid") == os.getpid():
                    ep_file.unlink(missing_ok=True)
        except Exception:
            pass

    def _remote_endpoint(self, root: Path) -> str | None:
        ep_file = self._endpoint_file(root)
        if not ep_file.is_file():
            return None
        try:
            data = json.loads(ep_file.read_text(encoding="utf-8"))
        except Exception:
            return None
        if data.get("pid") == os.getpid():
            return None
        return data.get("addr")

    def _call_remote(self, root: Path, op: str, **kwargs: Any) -> dict[str, Any]:
        addr = self._remote_endpoint(root)
        if not addr:
            raise CallbackError("no_pending_playback" if op == "claim" else "expired_run", 409)
        ctx = zmq.Context(io_threads=1)
        sock = ctx.socket(zmq.REQ)
        sock.setsockopt(zmq.LINGER, 0)
        sock.setsockopt(zmq.RCVTIMEO, 5000)
        sock.setsockopt(zmq.SNDTIMEO, 2000)
        try:
            sock.connect(addr)
            sock.send(json.dumps({"op": op, "root": str(root), **kwargs}).encode("utf-8"))
            resp = json.loads(sock.recv().decode("utf-8"))
        except zmq.ZMQError as exc:
            raise CallbackError("delivery_uncertain", 503) from exc
        finally:
            sock.close(linger=0)
            ctx.term()

        if not resp.get("ok"):
            raise CallbackError(resp.get("code", "invalid"), resp.get("status", 409))
        return resp

    def _handle_rpc(self, req: dict[str, Any]) -> dict[str, Any]:
        op = req.get("op")
        root = Path(req["root"]).resolve()
        if op == "claim":
            return {"ok": True, "token": self._claim_local(root)}
        if op == "check":
            reply = self._check_or_wait_local(root, req["token"], req["call"], req["signature"])
            return {"ok": True, "reply": reply}
        if op == "reserve":
            reply = self._reserve_local(root, req["token"], req["call"], req["signature"])
            return {"ok": True, "reply": reply}
        if op == "abort":
            self._abort_local(root, req["token"], req["call"])
            return {"ok": True}
        if op == "commit":
            self._commit_local(
                root,
                req["token"],
                req["call"],
                req["reply"],
                terminal=bool(req.get("terminal")),
                result=req.get("result"),
            )
            return {"ok": True}
        if op == "get_run":
            state, result = self._get_run_local(root, req["token"])
            return {"ok": True, "state": state, "result": result}
        raise CallbackError("unknown_operation", 404)

    def begin(self, timeout: float) -> str:
        root = self._root_key()
        root.mkdir(parents=True, exist_ok=True)
        with self._cond:
            if root in self._by_root:
                raise CallbackError("busy", 409)
            token = secrets.token_hex(24)
            (root / token).mkdir()
            self._by_root[root] = _PlaybackState(root, token, time.time() + timeout)
        self._ensure_rpc_server(root)
        return token

    def arm(self, token: str) -> None:
        root = self._root_key()
        with self._cond:
            cur = self._by_root.get(root)
            if cur and cur.token == token and cur.state == "reserved":
                cur.state = "starting"

    def _claim_local(self, root: Path) -> str:
        with self._cond:
            cur = self._by_root.get(root)
            if not cur or cur.state != "starting" or cur.deadline <= time.time():
                raise CallbackError("no_pending_playback", 409)
            cur.state = "playing"
            return cur.token

    def claim(self) -> str:
        root = self._root_key()
        with self._cond:
            if root in self._by_root:
                return self._claim_local(root)
        if self._remote_endpoint(root):
            return self._call_remote(root, "claim")["token"]
        raise CallbackError("no_pending_playback", 409)

    def _active_locked(self, root: Path, token: str) -> _PlaybackState:
        cur = self._by_root.get(root)
        if not cur or cur.token != token or cur.state != "playing" or cur.deadline <= time.time():
            raise CallbackError("expired_run", 409)
        return cur

    def revoke(self, token: str) -> None:
        root = self._root_key()
        with self._cond:
            cur = self._by_root.get(root)
            if cur and cur.token == token:
                cur.state = "stopping"
                cur.done_event.set()
                self._cond.notify_all()

    def release(self, token: str) -> None:
        root = self._root_key()
        with self._cond:
            cur = self._by_root.get(root)
            if cur and cur.token == token:
                cur.done_event.set()
                del self._by_root[root]
                self._cond.notify_all()
                shutil.rmtree(root / token, ignore_errors=True)
                self._remove_endpoint_file(root)

    def _get_run_local(self, root: Path, token: str) -> tuple[str | None, Any]:
        with self._cond:
            cur = self._by_root.get(root)
            if not cur or cur.token != token:
                return None, None
            return cur.state, cur.result

    def get_run(self, token: str) -> tuple[str | None, Any]:
        root = self._root_key()
        with self._cond:
            if root in self._by_root:
                return self._get_run_local(root, token)
        if self._remote_endpoint(root):
            try:
                resp = self._call_remote(root, "get_run", token=token)
                return resp.get("state"), resp.get("result")
            except CallbackError:
                return None, None
        return None, None

    def wait_for_completion(self, token: str, timeout: float,
                            stop_check=None) -> tuple[str | None, Any]:
        """Block on threading.Event without polling until finished, revoked, or timed out."""
        root = self._root_key()
        deadline = time.monotonic() + timeout
        with self._cond:
            cur = self._by_root.get(root)
            if not cur or cur.token != token:
                return None, None
            done_event = cur.done_event

        while True:
            if stop_check is not None:
                stop_check()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return self._get_run_local(root, token)
            wait_slice = min(remaining, 0.5) if stop_check is not None else remaining
            if done_event.wait(timeout=wait_slice):
                return self._get_run_local(root, token)

    def _check_or_wait_local(self, root: Path, token: str, call: str, signature: str) -> str | None:
        deadline = time.monotonic() + 5.0
        with self._cond:
            while True:
                cur = self._active_locked(root, token)
                saved = cur.calls.get(call)
                if saved is None:
                    return None
                if saved[0] != signature:
                    raise CallbackError("call_conflict", 409)
                if saved[1] is not None:
                    return saved[1]
                if not saved[2]:
                    raise CallbackError("delivery_uncertain", 409)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise CallbackError("delivery_uncertain", 409)
                self._cond.wait(timeout=remaining)

    def _reserve_local(self, root: Path, token: str, call: str, signature: str) -> str | None:
        deadline = time.monotonic() + 5.0
        with self._cond:
            while True:
                cur = self._active_locked(root, token)
                saved = cur.calls.get(call)
                if saved is None:
                    cur.calls[call] = [signature, None, True]
                    return None
                if saved[0] != signature:
                    raise CallbackError("call_conflict", 409)
                if saved[1] is not None:
                    return saved[1]
                if not saved[2]:
                    raise CallbackError("delivery_uncertain", 409)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise CallbackError("delivery_uncertain", 409)
                self._cond.wait(timeout=remaining)

    def _commit_local(self, root: Path, token: str, call: str, reply: str,
                      terminal: bool = False, result: Any = None) -> None:
        with self._cond:
            cur = self._active_locked(root, token)
            entry = cur.calls.get(call)
            if entry is not None:
                entry[1] = reply
                entry[2] = False
            if terminal:
                cur.result = result
                cur.state = "finished"
                cur.done_event.set()
            self._cond.notify_all()
        if terminal and bus.running:
            bus.publish("playback.finished", {"token": token, "result": result})

    def _abort_local(self, root: Path, token: str, call: str) -> None:
        with self._cond:
            cur = self._by_root.get(root)
            if cur and cur.token == token:
                entry = cur.calls.get(call)
                if entry is not None and entry[1] is None:
                    entry[2] = False
                self._cond.notify_all()

    def deliver(self, token: str, call: str, signature: str, prepare, terminal: bool = False) -> str:
        """Reserve before effects. Even a service crash leaves an uncertain call non-retryable."""
        root = self._root_key()
        is_local = False
        with self._cond:
            if root in self._by_root:
                is_local = True
                cached = self._check_or_wait_local(root, token, call, signature)
                if cached is not None:
                    return cached

        if is_local:
            handler = prepare()
            cached = self._reserve_local(root, token, call, signature)
            if cached is not None:
                return cached
            with self._delivery_lock:
                try:
                    with self._cond:
                        self._active_locked(root, token)
                    outcome = handler()
                    reply, result = outcome if isinstance(outcome, tuple) else (outcome, None)
                    self._commit_local(root, token, call, reply, terminal=terminal, result=result)
                    return reply
                except BaseException:
                    self._abort_local(root, token, call)
                    raise
        else:
            resp = self._call_remote(root, "check", token=token, call=call, signature=signature)
            if resp.get("reply") is not None:
                return resp["reply"]
            handler = prepare()
            resp = self._call_remote(root, "reserve", token=token, call=call, signature=signature)
            if resp.get("reply") is not None:
                return resp["reply"]
            with self._delivery_lock:
                try:
                    outcome = handler()
                except BaseException:
                    try:
                        self._call_remote(root, "abort", token=token, call=call)
                    except Exception:
                        pass
                    raise
                reply, result = outcome if isinstance(outcome, tuple) else (outcome, None)
                self._call_remote(
                    root,
                    "commit",
                    token=token,
                    call=call,
                    reply=reply,
                    terminal=terminal,
                    result=result,
                )
                return reply

    def reset_for_tests(self) -> None:
        with self._cond:
            for root, cur in list(self._by_root.items()):
                cur.done_event.set()
                self._remove_endpoint_file(root)
            self._by_root.clear()
            self._cond.notify_all()
        self._rpc_stop.set()
        if self._rpc_thread is not None and self._rpc_thread.is_alive():
            self._rpc_thread.join(timeout=2)
        self._rpc_thread = None
        self._rpc_addr = None


_coordinator = PlaybackCoordinator()


def begin(timeout: float) -> str:
    return _coordinator.begin(timeout)


def arm(token: str) -> None:
    _coordinator.arm(token)


def claim() -> str:
    return _coordinator.claim()


def revoke(token: str) -> None:
    _coordinator.revoke(token)


def release(token: str) -> None:
    _coordinator.release(token)


def get_run(token: str) -> tuple[str | None, Any]:
    return _coordinator.get_run(token)


def wait_for_completion(token: str, timeout: float, stop_check=None) -> tuple[str | None, Any]:
    return _coordinator.wait_for_completion(token, timeout, stop_check=stop_check)


def deliver(token: str, call: str, signature: str, prepare, terminal: bool = False) -> str:
    return _coordinator.deliver(token, call, signature, prepare, terminal=terminal)


def reset() -> None:
    _coordinator.reset_for_tests()
