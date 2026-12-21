"""Private same-user Unix IPC; no public network endpoint."""
from __future__ import annotations

import json
import os
import socket
import stat
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any

MAX_REQUEST = 256 * 1024
MAX_RESPONSE = 32 * 1024 * 1024


class IPCError(RuntimeError):
    pass


def runtime_dir() -> Path:
    override = os.environ.get("COMPUTERUSER_RUNTIME_DIR")
    if override:
        return Path(override).expanduser().absolute()
    root = os.environ.get("XDG_RUNTIME_DIR")
    if root:
        return Path(root) / "computeruser"
    # Local MCP clients may launch with a minimal environment. On a systemd
    # desktop, the canonical per-user runtime directory remains available.
    candidate = Path("/run/user") / str(os.getuid())
    try:
        info = candidate.lstat()
        if stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077:
            return candidate / "computeruser"
    except OSError:
        pass
    return Path(tempfile.gettempdir()) / f"computeruser-{os.getuid()}"


def ensure_private_dir(path: Path) -> Path:
    try:
        path.mkdir(mode=0o700, parents=False, exist_ok=True)
        info = path.lstat()
    except OSError as exc:
        raise IPCError(f"Cannot access private runtime directory {path}: {exc}") from exc
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise IPCError(f"Unsafe runtime directory (must be owned by you and mode 0700): {path}")
    return path


def default_socket_path() -> Path:
    return runtime_dir() / "control.sock"


def token_path(socket_path: str | Path | None = None) -> Path:
    return (Path(socket_path).parent if socket_path else runtime_dir()) / "agent.token"


def read_agent_token(socket_path: str | Path | None = None) -> str:
    override = os.environ.get("COMPUTERUSER_TOKEN")
    if override:
        return override
    path = token_path(socket_path)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        with os.fdopen(fd, "r", encoding="ascii") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise IPCError("Unsafe agent token file permissions")
            value = stream.read(1025).strip()
    except FileNotFoundError as exc:
        raise IPCError("Agent access is disabled. Start a workspace and enable AI access through the tray or CLI.") from exc
    except OSError as exc:
        raise IPCError(f"Cannot read agent token: {exc}") from exc
    if not value or len(value) > 1024:
        raise IPCError("Invalid agent token file")
    return value


class RequestGroup:
    """Track tray-only IPC connections so quitting does not wait on blocked reads.

    Closing a client connection does not undo a daemon action already accepted.
    """
    def __init__(self):
        self._lock = threading.Lock()
        self._closed = False
        self._sockets = set()

    @contextmanager
    def connection(self):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
            with self._lock:
                if self._closed:
                    raise IPCError("Tray is closing")
                self._sockets.add(conn)
            try:
                yield conn
            finally:
                with self._lock:
                    self._sockets.discard(conn)

    def request(self, method, params=None, **kwargs):
        return request(method, params, _group=self, **kwargs)

    def close(self):
        with self._lock:
            self._closed = True
            for conn in self._sockets:
                try:
                    conn.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                # Also interrupt a connection that has not connected yet.
                conn.close()


def request(method: str, params: dict[str, Any] | None = None, *, token: str | None = None,
            socket_path: str | Path | None = None, timeout: float = 30,
            _group: RequestGroup | None = None) -> Any:
    path = Path(socket_path) if socket_path else default_socket_path()
    payload = {"method": method, "params": params if params is not None else {}}
    if token is not None:
        payload["token"] = token
    line = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8") + b"\n"
    if len(line) > MAX_REQUEST:
        raise IPCError("Request exceeds allowed size")
    try:
        info = path.lstat()
        if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise IPCError(f"Unsafe control socket: {path}")
        with (_group.connection() if _group is not None else socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)) as conn:
            conn.settimeout(timeout)
            conn.connect(os.fspath(path))
            conn.sendall(line)
            with conn.makefile("rb") as stream:
                data = stream.readline(MAX_RESPONSE + 1)
    except (OSError, TimeoutError) as exc:
        raise IPCError(f"ComputerUser daemon unavailable: {exc}") from exc
    if not data or len(data) > MAX_RESPONSE or not data.endswith(b"\n"):
        raise IPCError("Invalid or oversized daemon response")
    try:
        result = json.loads(data)
    except (UnicodeDecodeError, ValueError) as exc:
        raise IPCError("Invalid daemon response") from exc
    if not isinstance(result, dict) or result.get("ok") is not True:
        raise IPCError(result.get("error", "Invalid daemon response") if isinstance(result, dict) else "Invalid daemon response")
    return result.get("result")


call = request
