"""Optional independent native Wayland desktop (headless Sway + private wayvnc).

No methods connect to the host compositor. The VNC transport is a pathname in
our own mode-0700 directory, NOT a TCP server. It is an input-only RFB client;
we capture the private output directly with grim. This is display isolation,
not an OS/filesystem security sandbox.
"""
from __future__ import annotations

import os
import shutil
import signal
import socket
import stat
import struct
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Optional, Sequence

from .profiles import browser_profile, identify_browser, persistent_profile_enabled, ProfileError


class WaylandError(RuntimeError):
    """The independent Wayland desktop could not perform an operation."""


_REQUIRED = ("sway", "wayvnc", "grim", "wtype")
_PNG = b"\x89PNG\r\n\x1a\n"
_BUTTONS = {"left": 1, "middle": 2, "right": 4, 1: 1, 2: 2, 3: 4}
_MODIFIERS = {
    "ctrl": "ctrl", "control": "ctrl", "control_l": "ctrl", "control_r": "ctrl",
    "shift": "shift", "shift_l": "shift", "shift_r": "shift",
    "alt": "alt", "alt_l": "alt", "alt_r": "alt",
    "super": "logo", "super_l": "logo", "super_r": "logo", "meta": "logo",
    "win": "logo", "logo": "logo", "altgr": "altgr",
}
_KEY_ALIASES = {
    "esc": "Escape", "escape": "Escape", "enter": "Return", "return": "Return",
    "tab": "Tab", "backspace": "BackSpace", "delete": "Delete", "del": "Delete",
    "insert": "Insert", "ins": "Insert", "pageup": "Page_Up", "pagedown": "Page_Down",
    "pgup": "Page_Up", "pgdn": "Page_Down", "home": "Home", "end": "End",
    "left": "Left", "right": "Right", "up": "Up", "down": "Down", "space": "space",
    "plus": "plus", "minus": "minus", "comma": "comma", "period": "period",
}


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    data = bytearray()
    while len(data) < n:
        part = sock.recv(n - len(data))
        if not part:
            raise WaylandError("Private input connection closed unexpectedly")
        data.extend(part)
    return bytes(data)


class _PrivateRFB:
    """Minimal RFB pointer transport; only an owner-only Unix socket is allowed."""

    def __init__(self, path: Path, expected_size: tuple[int, int]):
        # No network address API. Require the private runtime directory itself.
        info = path.parent.stat()
        sock_info = path.lstat()
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077
                or not stat.S_ISSOCK(sock_info.st_mode)
                or sock_info.st_uid != os.getuid() or sock_info.st_mode & 0o077):
            raise WaylandError("Private input socket has unsafe ownership or permissions")
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(4.0)
        try:
            self.sock.connect(str(path))
            self._handshake(expected_size)
        except (OSError, WaylandError) as exc:
            self.sock.close()
            if isinstance(exc, WaylandError):
                raise
            raise WaylandError(f"Private input connection failed: {exc}") from exc

    def _handshake(self, expected_size: tuple[int, int]) -> None:
        banner = _recv_exact(self.sock, 12)
        if banner not in (b"RFB 003.003\n", b"RFB 003.007\n", b"RFB 003.008\n"):
            raise WaylandError("Unsupported private RFB protocol version")
        self.sock.sendall(banner)
        if banner == b"RFB 003.003\n":
            if struct.unpack("!I", _recv_exact(self.sock, 4))[0] != 1:
                raise WaylandError("Unexpected authentication method on private input socket")
        else:
            count = _recv_exact(self.sock, 1)[0]
            if not count or 1 not in _recv_exact(self.sock, count):
                raise WaylandError("Unexpected authentication method on private input socket")
            self.sock.sendall(b"\x01")
            if banner == b"RFB 003.008\n" and struct.unpack("!I", _recv_exact(self.sock, 4))[0] != 0:
                raise WaylandError("Private input connection rejected")
        self.sock.sendall(b"\x01")  # ClientInit: share independent desktop, only our input client.
        header = _recv_exact(self.sock, 24)
        width, height = struct.unpack_from("!HH", header)
        name_length = struct.unpack_from("!I", header, 20)[0]
        if name_length > 65536:
            raise WaylandError("Invalid name length on private input socket")
        _recv_exact(self.sock, name_length)
        if (width, height) != expected_size:
            raise WaylandError(f"Private output size is {width}x{height}, expected {expected_size[0]}x{expected_size[1]}")

    def pointer(self, x: int, y: int, mask: int = 0) -> None:
        try:
            self.sock.sendall(struct.pack("!BBHH", 5, mask, x, y))
        except OSError as exc:
            raise WaylandError("Private input connection failed; restart the workspace") from exc

    def close(self) -> None:
        self.sock.close()


def _safe_environment(home: Path, runtime: Path) -> dict[str, str]:
    # Deliberately do not inherit DISPLAY, WAYLAND_DISPLAY, DBUS_SESSION_BUS_ADDRESS,
    # SWAYSOCK, XAUTHORITY, host XDG dirs, agent sockets, or arbitrary token variables.
    env = {k: os.environ[k] for k in ("PATH", "LANG", "LC_ALL", "LC_CTYPE", "TZ", "USER", "LOGNAME") if k in os.environ}
    env.setdefault("PATH", os.defpath)
    env.update({
        "HOME": str(home), "XDG_RUNTIME_DIR": str(runtime), "TMPDIR": str(home / "tmp"),
        "XDG_CONFIG_HOME": str(home / ".config"), "XDG_DATA_HOME": str(home / ".local" / "share"),
        "XDG_CACHE_HOME": str(home / ".cache"), "XDG_STATE_HOME": str(home / ".local" / "state"),
        "XDG_SESSION_TYPE": "wayland", "XDG_CURRENT_DESKTOP": "sway", "DESKTOP_SESSION": "sway",
        "GDK_BACKEND": "wayland", "QT_QPA_PLATFORM": "wayland", "MOZ_ENABLE_WAYLAND": "1",
        "SDL_VIDEODRIVER": "wayland", "ELECTRON_OZONE_PLATFORM_HINT": "wayland",
        # Explicitly invalid private bus address prevents auto-discovery of the host session bus.
        "DBUS_SESSION_BUS_ADDRESS": f"unix:path={runtime / 'private-dbus-unavailable'}",
        "WLR_BACKENDS": "headless", "WLR_HEADLESS_OUTPUTS": "1", "WLR_RENDERER": "pixman",
        "WLR_LIBINPUT_NO_DEVICES": "1", "WLR_RENDERER_ALLOW_SOFTWARE": "1",
    })
    return env


def _key_command(combo: str) -> list[str]:
    if not isinstance(combo, str) or not combo or len(combo) > 128:
        raise WaylandError("Invalid keyboard shortcut")
    parts = combo.strip().split("+")
    if not all(parts) or len(parts) > 8:
        raise WaylandError("Invalid keyboard shortcut (use Ctrl+Shift+S)")
    mods: list[str] = []
    key: Optional[str] = None
    for part in parts:
        part = part.strip()
        lower = part.lower()
        if lower in _MODIFIERS:
            if key is not None:
                raise WaylandError("Place modifiers before the final key")
            mod = _MODIFIERS[lower]
            if mod in mods:
                raise WaylandError("Duplicate modifier")
            mods.append(mod)
        else:
            if key is not None or not part or len(part) > 40 or not all(c.isascii() and (c.isalnum() or c == "_") for c in part):
                raise WaylandError("Invalid key name")
            key = _KEY_ALIASES.get(lower, part)
            if len(key) == 1:
                key = key.lower()
            if lower.startswith("f") and lower[1:].isdigit():
                key = lower.upper()
    if not mods and key is None:
        raise WaylandError("Invalid keyboard shortcut")
    commands: list[str] = []
    for mod in mods:
        commands.extend(("-M", mod))
    if key is not None:
        commands.extend(("-k", key))
    for mod in reversed(mods):
        commands.extend(("-m", mod))
    return commands


class WaylandDesktop:
    def __init__(self, width: int = 1280, height: int = 800):
        if type(width) is not int or type(height) is not int or not (320 <= width <= 3840 and 240 <= height <= 2160):
            raise WaylandError("Invalid virtual desktop size")
        self.width, self.height = width, height
        self._persistent_profiles = False
        self._lock = threading.RLock()
        self._root: Optional[Path] = None
        self._env: dict[str, str] = {}
        self._proc: dict[str, subprocess.Popen] = {}
        self._apps: list[subprocess.Popen] = []
        self._rfb: Optional[_PrivateRFB] = None
        self._cursor = (self.width // 2, self.height // 2)
        self._bins: dict[str, str] = {}

    def missing_dependencies(self) -> list[str]:
        return [name for name in _REQUIRED if shutil.which(name) is None]

    def status(self) -> dict:
        with self._lock:
            running = bool(self._rfb and set(self._proc) == {"sway", "wayvnc"} and all(p.poll() is None for p in self._proc.values()))
            return {"running": running, "backend": "wayland", "display": self._env.get("WAYLAND_DISPLAY") if running else None,
                    "width": self.width, "height": self.height, "missing_dependencies": self.missing_dependencies(),
                    "sandboxed": False, "cursor": list(self._cursor) if running else None,
                    "window_manager": "sway" if running else None, "profile_isolation": True,
                    "native_wayland_only": True, "persistent_browser_profiles": self._persistent_profiles}

    def start(self) -> dict:
        with self._lock:
            if self.status()["running"]:
                return self.status()
            self.stop()
            self._persistent_profiles = persistent_profile_enabled()
            missing = self.missing_dependencies()
            if missing:
                raise WaylandError("Wayland backend unavailable; missing dependencies: " + ", ".join(missing))
            self._bins = {name: os.path.abspath(shutil.which(name) or name) for name in _REQUIRED}
            self._root = Path(tempfile.mkdtemp(prefix="cu-wl-"))
            try:
                self._root.chmod(0o700)
                home, runtime = self._root / "home", self._root / "run"
                home.mkdir(mode=0o700)
                runtime.mkdir(mode=0o700)
                self._env = _safe_environment(home, runtime)
                for name in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME", "TMPDIR"):
                    Path(self._env[name]).mkdir(mode=0o700, parents=True, exist_ok=True)
                config = self._root / "sway.conf"
                config.write_text(f"xwayland disable\noutput HEADLESS-1 mode {self.width}x{self.height}\noutput HEADLESS-1 scale 1\n", encoding="utf-8")
                # Avoid loading the user's Sway config or executing their startup commands.
                self._spawn_service("sway", [self._bins["sway"], "-c", str(config)])
                display = self._wait_socket("sway", runtime, "wayland-*")
                self._env["WAYLAND_DISPLAY"] = display.name
                # Explicit config and Unix-only listener; don't load the user's wayvnc config.
                vnc_config = self._root / "wayvnc.conf"
                vnc_config.write_text("enable_auth=false\n", encoding="utf-8")
                listener = runtime / "input.sock"
                self._spawn_service("wayvnc", [self._bins["wayvnc"], "--config", str(vnc_config),
                                               "--output", "HEADLESS-1", "--socket", str(runtime / "vncctl.sock"),
                                               "--max-fps", "5", "--unix-socket", str(listener)])
                self._wait_socket("wayvnc", runtime, listener.name)
                listener.chmod(0o600)
                self._rfb = _PrivateRFB(listener, (self.width, self.height))
                self._send_pointer(*self._cursor)
                # Validate actual output before reporting success.
                self.screenshot()
                return self.status()
            except BaseException:
                self.stop()
                raise

    def _spawn_service(self, name: str, cmd: list[str]) -> None:
        assert self._root is not None
        with (self._root / f"{name}.log").open("wb") as log:
            try:
                self._proc[name] = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                                     cwd=str(self._root), env=self._env, start_new_session=True)
            except OSError as exc:
                raise WaylandError(f"Could not start private {name}: {exc}") from exc

    def _wait_socket(self, service: str, directory: Path, pattern: str) -> Path:
        deadline = time.monotonic() + 8.0
        proc = self._proc[service]
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                raise WaylandError(f"Private {service} exited before readiness (code {proc.returncode})")
            for path in directory.glob(pattern):
                try:
                    info = path.lstat()
                except FileNotFoundError:
                    continue
                if stat.S_ISSOCK(info.st_mode) and info.st_uid == os.getuid():
                    return path
            time.sleep(0.05)
        raise WaylandError(f"Timed out waiting for private {service}")

    @staticmethod
    def _terminate(proc: subprocess.Popen) -> None:
        if proc.poll() is not None:
            return
        try:
            os.killpg(proc.pid, signal.SIGTERM)
            proc.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait(timeout=2.0)
            except (ProcessLookupError, subprocess.TimeoutExpired):
                pass
        except ProcessLookupError:
            pass

    def stop(self) -> None:
        with self._lock:
            if self._rfb:
                self._rfb.close()
                self._rfb = None
            for proc in reversed(self._apps):
                self._terminate(proc)
            self._apps.clear()
            for proc in reversed(list(self._proc.values())):
                self._terminate(proc)
            self._proc.clear()
            if self._root:
                shutil.rmtree(self._root, ignore_errors=True)
                self._root = None
            self._env = {}
            self._bins = {}
            self._cursor = (self.width // 2, self.height // 2)

    def _ensure_running(self) -> None:
        if not self.status()["running"]:
            raise WaylandError("Private Wayland desktop is not running")

    def _run(self, argv: list[str], *, data: Optional[bytes] = None, timeout: float = 10.0) -> bytes:
        assert self._root is not None
        try:
            proc = subprocess.run(argv, input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  cwd=str(self._root), env=self._env, timeout=timeout, check=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise WaylandError(f"Private desktop command failed: {Path(argv[0]).name}") from exc
        if proc.returncode:
            raise WaylandError(f"Private desktop command {Path(argv[0]).name} failed (code {proc.returncode})")
        return proc.stdout

    def screenshot(self) -> bytes:
        with self._lock:
            self._ensure_running()
            png = self._run([self._bins["grim"], "-c", "-o", "HEADLESS-1", "-t", "png", "-"])
            if len(png) < 24 or not png.startswith(_PNG) or struct.unpack_from("!II", png, 16) != (self.width, self.height):
                raise WaylandError("Private screenshot had an unexpected format or size")
            return png

    def _position(self, x: int, y: int) -> tuple[int, int]:
        if type(x) is not int or type(y) is not int or not (0 <= x < self.width and 0 <= y < self.height):
            raise WaylandError("Coordinates must be within the private desktop")
        return x, y

    def _send_pointer(self, x: int, y: int, mask: int = 0) -> None:
        self._ensure_running()
        assert self._rfb is not None
        self._rfb.pointer(x, y, mask)
        self._cursor = (x, y)

    def move(self, x: int, y: int) -> None:
        with self._lock:
            self._send_pointer(*self._position(x, y))

    def _button(self, button: str | int) -> int:
        if isinstance(button, bool) or button not in _BUTTONS:
            raise WaylandError("Unsupported mouse button (left, middle, right)")
        return _BUTTONS[button]

    def click(self, x: int, y: int, button: str | int = "left") -> None:
        with self._lock:
            x, y = self._position(x, y)
            mask = self._button(button)
            self._send_pointer(x, y)
            self._send_pointer(x, y, mask)
            self._send_pointer(x, y)

    def drag(self, x1: int, y1: int, x2: int, y2: int, button: str | int = "left") -> None:
        with self._lock:
            self._position(x1, y1)
            self._position(x2, y2)
            mask = self._button(button)
            self._send_pointer(x1, y1)
            self._send_pointer(x1, y1, mask)
            try:
                for i in range(1, 9):
                    self._send_pointer(round(x1 + (x2-x1)*i/8), round(y1 + (y2-y1)*i/8), mask)
                    time.sleep(0.012)
            finally:
                self._send_pointer(x2, y2)

    def scroll(self, dx: int, dy: int) -> None:
        with self._lock:
            if type(dx) is not int or type(dy) is not int or max(abs(dx), abs(dy)) > 100:
                raise WaylandError("Scroll steps must be integers between -100 and 100")
            self._ensure_running()
            for steps, pos, neg in ((dx, 64, 32), (dy, 16, 8)):
                for _ in range(abs(steps)):
                    self._send_pointer(*self._cursor, pos if steps > 0 else neg)
                    self._send_pointer(*self._cursor)

    def type_text(self, text: str) -> None:
        with self._lock:
            self._ensure_running()
            if not isinstance(text, str) or "\0" in text or len(text) > 10000:
                raise WaylandError("Invalid text (maximum of 10000 characters)")
            if text:
                # stdin prevents option injection and avoids exposing typed text in process argv.
                self._run([self._bins["wtype"], "-"], data=text.encode("utf-8"), timeout=30.0)

    def key(self, combo: str) -> None:
        with self._lock:
            self._ensure_running()
            self._run([self._bins["wtype"], *_key_command(combo)])

    def launch(self, app: str, args: Sequence[str] = ()) -> dict:
        with self._lock:
            self._ensure_running()
            assert self._root is not None
            if not isinstance(app, str) or not app or "\0" in app or (isinstance(args, str) or not all(isinstance(a, str) and "\0" not in a for a in args)):
                raise WaylandError("Invalid application command")
            exe = shutil.which(app)
            if not exe:
                raise WaylandError(f"Application unavailable: {app}")
            app_args = list(args)
            browser = identify_browser(app, exe)
            if browser is not None:
                if any(a.startswith("-") for a in app_args):
                    raise WaylandError("Custom browser options are not allowed")
                family, product = browser
                try:
                    profile = browser_profile(self._root, product, persistent=self._persistent_profiles)
                except (OSError, ProfileError) as exc:
                    raise WaylandError(f"Cannot prepare isolated browser profile: {exc}") from exc
                if family == "firefox":
                    app_args = ["--no-remote", "--new-instance", "--profile", str(profile), *app_args]
                else:
                    app_args = [f"--user-data-dir={profile}", "--ozone-platform=wayland", "--no-first-run", *app_args]
            try:
                p = subprocess.Popen([exe, *app_args], cwd=str(self._root / "home"), env=self._env,
                                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL, start_new_session=True)
            except OSError as exc:
                raise WaylandError(f"Application could not be launched: {app}") from exc
            self._apps = [p for p in self._apps if p.poll() is None]
            self._apps.append(p)
            return {"app": app, "pid": p.pid}
