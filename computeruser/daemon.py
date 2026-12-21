"""Consent and lifecycle controller. IPC is deliberately local-only."""
from __future__ import annotations

import argparse
import base64
import collections
import fcntl
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import shutil
import signal
import socket
import socketserver
import stat
import struct
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from . import __version__
from .ipc import IPCError, MAX_REQUEST, MAX_RESPONSE, default_socket_path, ensure_private_dir, token_path
from .platforms import create_desktop, host_info

LOG = logging.getLogger("computeruser")
APPLICATIONS = {
    "browser": ("firefox", "librewolf", "chromium", "chromium-browser", "google-chrome", "brave-browser"),
    "firefox": ("firefox", "librewolf"),
    "chromium": ("chromium", "chromium-browser", "google-chrome", "brave-browser"),
    "editor": ("mousepad", "xed", "gedit", "gnome-text-editor", "kwrite", "kate"),
    "calculator": ("gnome-calculator", "kcalc", "galculator", "qalculate-gtk"),
    "files": ("thunar", "nautilus", "dolphin", "pcmanfm", "nemo"),
}
ACTIONS = {"move", "click", "drag", "scroll", "type", "key", "launch"}


class ControlError(RuntimeError):
    pass


def _int(value: Any, label: str, minimum: int, maximum: int) -> int:
    if type(value) is not int or not minimum <= value <= maximum:
        raise ControlError(f"{label} must be an integer from {minimum} to {maximum}")
    return value


def _text(value: Any, label: str, limit: int, *, empty: bool = False) -> str:
    if not isinstance(value, str) or (not value and not empty) or len(value) > limit or "\0" in value:
        raise ControlError(f"Invalid {label} (maximum {limit} characters)")
    return value


def _button(value: Any) -> Any:
    if (type(value) is int and value in (1, 2, 3)) or (isinstance(value, str) and value in ("left", "middle", "right")):
        return value
    raise ControlError("button must be left, middle, right, 1, 2 or 3")


class Controller:
    def __init__(self, path: Path, desktop_factory=create_desktop):
        self.path = Path(path)
        self.desktop_factory = desktop_factory
        self.lock = threading.RLock()
        self.desktop = None
        self.state = "stopped"
        self.token: str | None = None
        self.takeover_reason: str | None = None
        self.tasks: dict[str, dict] = {}
        self.events = collections.deque(maxlen=256)
        self.session_id: str | None = None
        self.viewer_toggle_count = 0
        self.approval: dict | None = None
        self.cursor_events: collections.deque = collections.deque(maxlen=32)
        self.cursor_sequence = 0
        self.manual_button = None
        self.manual_position = (0, 0)

    def _record(self, actor: str, action: str) -> None:
        # Never record screenshot pixels, typed text, credentials, or task content.
        self.events.append({"time": time.time(), "actor": actor, "action": action, "state": self.state})

    def _remove_token_file(self) -> None:
        try:
            token_path(self.path).unlink(missing_ok=True)
        except OSError:
            LOG.warning("Unable to remove token file; daemon token was revoked")

    def _revoke(self) -> None:
        self.token = None
        self._remove_token_file()

    def _enable(self) -> None:
        value = secrets.token_urlsafe(32)
        path = token_path(self.path)
        temp = path.with_name(f".agent-{secrets.token_hex(8)}.tmp")
        try:
            fd = os.open(temp, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "w", encoding="ascii") as stream:
                stream.write(value + "\n")
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)
        self.token = value

    def close(self) -> None:
        with self.lock:
            self._stop()

    def _stop(self) -> None:
        self._release_manual()
        self._revoke()
        self.state = "stopped"
        self.takeover_reason = None
        self.session_id = None
        self.tasks.clear()
        self.approval = None
        self.cursor_events.clear()
        self.cursor_sequence = 0
        desktop, self.desktop = self.desktop, None
        if desktop is not None:
            desktop.stop()

    def _running(self) -> bool:
        return bool(self.desktop is not None and self.desktop.status().get("running"))

    def _check_desktop(self) -> None:
        if self.desktop is not None and not self._running():
            self._stop()

    def _status(self) -> dict:
        info = self.desktop.status() if self.desktop is not None else {"running": False, "sandboxed": False}
        return {"version": __version__, "running": bool(info.get("running")), "state": self.state,
                "agent_enabled": self.token is not None, "desktop": info, "host": host_info(),
                "session_id": self.session_id, "takeover_reason": self.takeover_reason,
                "viewer_toggle_count": self.viewer_toggle_count, "approval": self.approval.copy() if self.approval else None,
                "task_queue_count": sum(task["status"] == "queued" for task in self.tasks.values()),
                "task_count": len(self.tasks), "available_apps": [key for key, names in APPLICATIONS.items() if any(shutil.which(x) for x in names)]}

    def _viewer_state(self) -> dict:
        info = self.desktop.status() if self.desktop is not None else {}
        return {"cursor": info.get("cursor"), "cursor_events": list(self.cursor_events),
                "session_id": self.session_id, "state": self.state,
                "running": bool(info.get("running"))}

    def _local_status(self) -> dict:
        result = self._status()
        desktop = self.desktop
        framebuffer = getattr(desktop, "viewer_framebuffer", None)
        result["viewer"] = {"framebuffer": framebuffer() if callable(framebuffer) else None,
                            "live_buttons": callable(getattr(desktop, "button_down", None)) and callable(getattr(desktop, "button_up", None))}
        return result

    def _release_manual(self) -> None:
        if self.manual_button is not None:
            button, self.manual_button = self.manual_button, None
            try:
                self.desktop.button_up(*self.manual_position, button)
            except Exception:
                LOG.warning("Manual pointer release failed")

    def _manual_pointer(self, op: str, p: dict) -> dict:
        self._require_running()
        if self.state != "takeover": raise ControlError("Take over the workspace before sending manual input")
        d = self.desktop
        info = d.status()
        x = _int(p.get("x"), "x", 0, int(info["width"])-1)
        y = _int(p.get("y"), "y", 0, int(info["height"])-1)
        button = _button(p.get("button", "left"))
        button = {1:"left", 2:"middle", 3:"right"}.get(button, button)
        if not callable(getattr(d, "button_down", None)) or not callable(getattr(d, "button_up", None)):
            raise ControlError("Backend does not support live pointer buttons")
        self.manual_position = (x, y)
        if op == "button_down":
            self._release_manual()
            self.manual_button = button
            try: d.button_down(x, y, button)
            except Exception:
                self._release_manual()
                raise
        elif self.manual_button is not None:
            self._release_manual()
        return {"performed": op}

    def _require_running(self) -> None:
        if not self._running():
            raise ControlError("No AI workspace is running. Start it through the tray or CLI.")

    def _start(self, params: dict) -> dict:
        if self._running():
            raise ControlError("A workspace is already running")
        self._stop()
        width = _int(params.get("width", 1280), "width", 320, 3840)
        height = _int(params.get("height", 800), "height", 240, 2160)
        backend = _text(params.get("backend", "auto"), "backend", 16)
        if backend not in {"auto", "x11", "wayland"}:
            raise ControlError("Backend must be auto, wayland or x11")
        desktop = self.desktop_factory(backend, width, height)
        try:
            desktop.start()
            if not desktop.status().get("running"):
                raise ControlError("Backend did not start a dedicated desktop")
        except Exception:
            desktop.stop()
            raise
        self.desktop = desktop
        self.state = "ready"
        self.session_id = uuid.uuid4().hex
        return self._status()

    def _shot(self, p: dict | None = None, *, local_viewer: bool = False) -> dict:
        self._require_running()
        data = self.desktop.screenshot()
        if not isinstance(data, bytes) or len(data) < 24 or data[:8] != b"\x89PNG\r\n\x1a\n" or len(data) > 20 * 1024 * 1024:
            raise ControlError("Backend returned an invalid or oversized PNG")
        width, height = struct.unpack(">II", data[16:24])
        digest = hashlib.sha256(data).hexdigest()
        metadata = {"mime_type": "image/png", "sha256": digest, "width": width, "height": height,
                    "cursor": self.desktop.status().get("cursor"), "state": self.state}
        if local_viewer:
            # Ephemeral animation metadata: only agent pointer positions, no text or credentials.
            metadata.update(session_id=self.session_id, cursor_events=list(self.cursor_events))
        known = (p or {}).get("if_changed_since")
        if known is not None:
            if not isinstance(known, str) or not re.fullmatch(r"[a-f0-9]{64}", known):
                raise ControlError("if_changed_since must be a SHA-256 hexadecimal digest")
            if known == digest:
                return {**metadata, "unchanged": True}
        return {**metadata, "data": base64.b64encode(data).decode("ascii"), "unchanged": False}

    def _pointer_event(self, kind: str, start, end) -> None:
        self.cursor_sequence += 1
        self.cursor_events.append({"seq": self.cursor_sequence, "kind": kind,
                                   "start": list(start) if start else list(end), "end": list(end),
                                   "at": time.monotonic()})

    def _input(self, op: str, p: dict, *, agent: bool = False) -> Any:
        self._require_running()
        d = self.desktop
        status = d.status()
        width, height = int(status["width"]), int(status["height"])
        def xy(x: str, y: str):
            return (_int(p.get(x), x, 0, width - 1), _int(p.get(y), y, 0, height - 1))
        if op == "move":
            end = xy("x", "y")
            d.move(*end)
            if not agent: self.manual_position = end
            if agent: self._pointer_event("move", status.get("cursor"), end)
        elif op == "click":
            end = xy("x", "y")
            d.click(*end, _button(p.get("button", "left")))
            if agent: self._pointer_event("click", status.get("cursor"), end)
        elif op == "drag":
            start, end = xy("x1", "y1"), xy("x2", "y2")
            d.drag(*start, *end, _button(p.get("button", "left")))
            if agent: self._pointer_event("drag", start, end)
        elif op == "scroll":
            d.scroll(_int(p.get("dx", 0), "dx", -50, 50), _int(p.get("dy", 0), "dy", -50, 50))
        elif op == "type":
            d.type_text(_text(p.get("text"), "text", 4096, empty=True))
        elif op == "key":
            combo = _text(p.get("combo"), "combo", 100)
            if not re.fullmatch(r"[A-Za-z0-9_]+(?:\+[A-Za-z0-9_]+){0,5}", combo):
                raise ControlError("Invalid key combination, use e.g. ctrl+shift+t or Return")
            d.key(combo)
        elif op == "launch":
            app = _text(p.get("app"), "app", 40)
            if app not in APPLICATIONS:
                raise ControlError("App must be one of: " + ", ".join(APPLICATIONS))
            executable = next((found for name in APPLICATIONS[app] if (found := shutil.which(name))), None)
            if not executable:
                raise ControlError(f"No installed application found for {app}")
            result = d.launch(executable, ())
            return {"app": app, "process": result}
        return {"performed": op}

    def _takeover(self, reason: str) -> dict:
        self._require_running()
        self.takeover_reason = reason
        self.state = "takeover"
        return self._status()

    def _delegate(self, p: dict) -> dict:
        if len(self.tasks) >= 100:
            raise ControlError("Task queue is full")
        target = _text(p.get("target"), "target", 120)
        task = _text(p.get("task"), "task", 4000)
        task_id = uuid.uuid4().hex
        item = {"task_id": task_id, "target": target, "task": task, "status": "queued", "created": time.time()}
        self.tasks[task_id] = item
        return {"task_id": task_id, "status": "queued", "note": "Local handoff queue only; no external agent was invoked."}

    def _task(self, p: dict) -> dict:
        key = _text(p.get("task_id"), "task_id", 80)
        if key not in self.tasks:
            raise ControlError("Task not found")
        return self.tasks[key]

    def _human(self, op: str, p: dict) -> Any:
        if op == "status": return self._local_status()
        if op == "viewer_state": return self._viewer_state()
        if op in {"button_down", "button_up"}: return self._manual_pointer(op, p)
        if op == "release_pointer":
            self._release_manual()
            return {"released": True}
        if op == "activity": return list(self.events)
        if op == "viewer_toggle":
            self.viewer_toggle_count += 1
            return self._status()
        if op == "start": return self._start(p)
        if op == "stop":
            self._stop()
            return self._status()
        if op == "enable_agent":
            self._require_running()
            if self.state == "takeover": raise ControlError("Finish manual takeover first")
            if self.approval and self.approval["status"] == "pending": raise ControlError("Review the pending approval first")
            self._enable()
            self.state = "active"
            return self._status()
        if op == "revoke":
            self._revoke()
            if self.approval and self.approval["status"] == "pending": self.approval["status"] = "rejected"
            if self.state not in {"stopped", "takeover"}: self.state = "ready"
            return self._status()
        if op == "pause":
            self._require_running()
            if self.state == "takeover": raise ControlError("Manual takeover is already active")
            self.state = "paused"
            return self._status()
        if op == "resume":
            self._require_running()
            if self.state == "takeover": raise ControlError("Finish manual takeover first")
            if not self.token: raise ControlError("Enable agent access first")
            if self.approval and self.approval["status"] == "pending": raise ControlError("Review the pending approval first")
            self.state = "active"
            return self._status()
        if op == "approval_resolve":
            if not self.approval or self.approval["status"] != "pending": raise ControlError("No pending approval")
            if p.get("approval_id") != self.approval["approval_id"]: raise ControlError("Approval ID does not match the pending request")
            decision = p.get("decision")
            if decision not in ("approved", "rejected"): raise ControlError("Invalid approval decision")
            self.approval["status"] = decision
            return self._status()
        if op == "takeover": return self._takeover(_text(p.get("reason", "Manual control requested"), "reason", 500))
        if op == "finish_takeover":
            self._require_running()
            if self.state != "takeover": raise ControlError("No manual takeover is active")
            self._release_manual()
            self.takeover_reason = None
            self.state = "paused"
            return self._status()
        if op == "screenshot": return self._shot(p, local_viewer=True)
        if op in ACTIONS:
            if self.state != "takeover": raise ControlError("Take over the workspace before sending manual input")
            return self._input(op, p)
        if op == "task_list": return list(self.tasks.values())
        if op == "task_resolve":
            item = self._task(p)
            if item["status"] != "queued": raise ControlError("Task is already resolved")
            status = p.get("status")
            if status not in ("completed", "rejected"): raise ControlError("Invalid task status")
            item.update(status=status, result=_text(p.get("result", ""), "result", 4000, empty=True), resolved=time.time())
            return item.copy()
        raise ControlError("Unknown local control method")

    def _agent(self, op: str, p: dict) -> Any:
        if op == "status": return self._status()
        if op == "task_status": return self._task(p).copy()
        if op == "inbox":
            target = p.get("target")
            if target is not None: _text(target, "target", 120)
            return [item.copy() for item in self.tasks.values() if item["status"] == "queued" and (target is None or item["target"] == target)]
        if self.state != "active": raise ControlError(f"Agent actions are blocked while workspace state is {self.state}")
        if op == "screenshot": return self._shot(p)
        if op in ACTIONS: return self._input(op, p, agent=True)
        if op == "request_takeover": return self._takeover(_text(p.get("reason"), "reason", 500))
        if op == "request_approval":
            self.approval = {"approval_id": uuid.uuid4().hex, "action": _text(p.get("action"), "action", 1000), "status": "pending"}
            self.state = "paused"
            return self.approval.copy()
        if op == "delegate": return self._delegate(p)
        raise ControlError("Unknown agent tool")

    def dispatch(self, message: Any) -> Any:
        if not isinstance(message, dict) or not isinstance(message.get("method"), str) or not isinstance(message.get("params", {}), dict):
            raise ControlError("Expected a method and object params")
        method = message["method"]
        params = message.get("params", {})
        actor, sep, op = method.partition(".")
        if not sep or actor not in {"human", "agent"}: raise ControlError("Unknown method namespace")
        with self.lock:
            self._check_desktop()
            if actor == "agent":
                submitted = message.get("token")
                if not self.token or not isinstance(submitted, str) or not hmac.compare_digest(self.token.encode(), submitted.encode()):
                    raise ControlError("Agent access is not authorized")
                result = self._agent(op, params)
            else:
                result = self._human(op, params)
            if op not in {"status", "screenshot", "viewer_state", "activity", "task_status", "inbox", "task_list"}: self._record(actor, op)
            return result


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        try:
            _, uid, _ = struct.unpack("3i", self.request.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")))
            if uid != os.getuid(): return
            self.request.settimeout(35)
            data = self.rfile.readline(MAX_REQUEST + 1)
            if not data or len(data) > MAX_REQUEST or not data.endswith(b"\n"):
                raise ControlError("Invalid or oversized request")
            message = json.loads(data)
            response = {"ok": True, "result": self.server.controller.dispatch(message)}
        except (ControlError, IPCError, ValueError, RuntimeError, OSError) as exc:
            response = {"ok": False, "error": str(exc)[:1000]}
        except Exception as exc:
            LOG.warning("Unexpected request failure: %s", type(exc).__name__)
            response = {"ok": False, "error": "Unexpected backend error"}
        try:
            encoded = json.dumps(response, ensure_ascii=False, allow_nan=False).encode() + b"\n"
            if len(encoded) > MAX_RESPONSE: encoded = b'{"ok":false,"error":"Response too large"}\n'
            self.wfile.write(encoded)
        except (OSError, ValueError):
            pass


class Server(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True
    allow_reuse_address = False
    def __init__(self, path, controller):
        self.controller = controller
        super().__init__(str(path), Handler)


def serve(path: Path, *, autostart: bool = True, backend: str = "auto") -> None:
    path = path.absolute()
    ensure_private_dir(path.parent)
    lock_path = path.parent / "daemon.lock"
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    controller = None
    server = None
    stopping = threading.Event()
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise IPCError("Unsafe daemon lock file")
        try: fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc: raise IPCError("A ComputerUser daemon is already running") from exc
        if path.exists() or path.is_symlink():
            info = path.lstat()
            if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid(): raise IPCError("Unsafe existing control socket")
            path.unlink()
        controller = Controller(path)
        controller._remove_token_file()
        old_umask = os.umask(0o077)
        try: server = Server(path, controller)
        finally: os.umask(old_umask)
        os.chmod(path, 0o600)
        server.timeout = 0.3
        for sig in (signal.SIGINT, signal.SIGTERM): signal.signal(sig, lambda *_: stopping.set())
        LOG.info("Listening on private Unix socket %s", path)
        if autostart and not stopping.is_set():
            try:
                controller._start({"backend": backend})
                LOG.info("AI workspace automatically started; agent access remains disabled")
            except Exception as exc:
                LOG.warning("Automatic workspace start failed: %s. Start it manually after fixing dependencies.", exc)
        while not stopping.is_set(): server.handle_request()
    finally:
        if controller is not None:
            try: controller.close()
            except Exception: LOG.warning("Workspace cleanup reported an error")
        if server is not None:
            server.server_close()
            path.unlink(missing_ok=True)
        os.close(fd)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="ComputerUser local daemon")
    parser.add_argument("--socket", type=Path, default=default_socket_path())
    parser.add_argument("--no-autostart-workspace", action="store_true", help="Start only the daemon; leave the workspace stopped")
    parser.add_argument("--workspace-backend", choices=("auto", "x11", "wayland"), default="auto")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try: serve(args.socket, autostart=not args.no_autostart_workspace, backend=args.workspace_backend)
    except (IPCError, OSError) as exc:
        LOG.error("%s", exc)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
