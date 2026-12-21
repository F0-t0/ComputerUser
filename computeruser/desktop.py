"""Independent graphical workspace backed by an authenticated Xvfb display.

This works on top of either Wayland or X11 hosts without injecting host input.
It is display/profile isolation, *not* an OS sandbox: launched programs still
run with the same Unix account. A controller must authorize app launches and
serialize AI and human input separately.
"""
from __future__ import annotations

import os
import re
import secrets
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Sequence

from .profiles import browser_profile, identify_browser, persistent_profile_enabled, ProfileError


class DesktopError(RuntimeError):
    """The virtual display is unavailable or an operation failed."""


_REQUIRED = ("Xvfb", "xauth", "xdotool")
_BUTTONS = {"left": 1, "middle": 2, "right": 3, 1: 1, 2: 2, 3: 3}
_PNG = b"\x89PNG\r\n\x1a\n"
_KEY_PATTERN = re.compile(r"[A-Za-z0-9_]+(?:\+[A-Za-z0-9_]+)*\Z")


class Desktop:
    """Own one dedicated virtual display. All commands fail closed when stopped."""

    def __init__(self, width: int = 1280, height: int = 800):
        if type(width) is not int or type(height) is not int or not (
            320 <= width <= 3840 and 240 <= height <= 2160
        ):
            raise ValueError("Resolution must be 320×240 to 3840×2160")
        self.width = width
        self.height = height
        self._lock = threading.RLock()
        self._server: subprocess.Popen | None = None
        self._apps: list[subprocess.Popen] = []
        self._root: Path | None = None
        self._display: str | None = None
        self._env: dict[str, str] | None = None
        self._commands: dict[str, str] = {}
        self._cursor = [width // 2, height // 2]
        self._wm = False
        self._persistent_profiles = False

    @staticmethod
    def _find_commands() -> dict[str, str]:
        found: dict[str, str] = {}
        for name in (*_REQUIRED, "import", "magick", "openbox"):
            executable = shutil.which(name)
            if executable:
                found[name] = os.path.abspath(executable)
        return found

    @staticmethod
    def _missing(commands: dict[str, str]) -> list[str]:
        missing = [name for name in _REQUIRED if name not in commands]
        if not ("import" in commands or "magick" in commands):
            missing.append("ImageMagick (import or magick)")
        return missing

    def _running(self) -> bool:
        return bool(self._server is not None and self._server.poll() is None
                    and self._display and self._env and self._root)

    def status(self) -> dict:
        with self._lock:
            running = self._running()
            commands = self._commands if running else self._find_commands()
            return {
                "running": running,
                "backend": "xvfb",
                "display": self._display if running else None,
                "width": self.width,
                "height": self.height,
                "cursor": list(self._cursor) if running else None,
                "missing_dependencies": self._missing(commands),
                "window_manager": "openbox" if running and self._wm else None,
                "optional_dependencies": ([] if "openbox" in commands else ["openbox"]),
                "sandboxed": False,
                "profile_isolation": True,
                "persistent_browser_profiles": self._persistent_profiles,
            }

    def viewer_framebuffer(self) -> str | None:
        # Only the local human IPC status exposes this private read-only source.
        with self._lock:
            if not self._running() or self._root is None:
                return None
            path = self._root / "Xvfb_screen0"
            return str(path) if path.is_file() else None

    def _make_environment(self, root: Path, display: str) -> dict[str, str]:
        folders = {
            "HOME": "home",
            "XDG_CONFIG_HOME": "config",
            "XDG_DATA_HOME": "data",
            "XDG_CACHE_HOME": "cache",
            "XDG_STATE_HOME": "state",
            "XDG_RUNTIME_DIR": "runtime",
            "TMPDIR": "tmp",
        }
        # Do not inherit host session sockets, credentials, HOME, shell hooks,
        # Wayland, audio, browser, SSH or DBus environment variables.
        env = {key: value for key, value in os.environ.items()
               if key in {"PATH", "LANG", "LANGUAGE", "TZ", "USER", "LOGNAME"}
               or key.startswith("LC_")}
        env.setdefault("PATH", os.defpath)
        env.setdefault("LANG", "C.UTF-8")
        for key, child in folders.items():
            path = root / child
            path.mkdir(mode=0o700, exist_ok=True)
            env[key] = str(path)
        env.update({
            "DISPLAY": display,
            "XAUTHORITY": str(root / "Xauthority"),
            "XDG_SESSION_TYPE": "x11",
            "XDG_CURRENT_DESKTOP": "Openbox",
            "XDG_SESSION_DESKTOP": "openbox",
            "GDK_BACKEND": "x11",
            "QT_QPA_PLATFORM": "xcb",
            "MOZ_ENABLE_WAYLAND": "0",
            # Explicitly invalid private endpoint disables host bus autolaunch.
            "DBUS_SESSION_BUS_ADDRESS": f"unix:path={root / 'runtime' / 'no-session-bus'}",
        })
        return env

    @staticmethod
    def _choose_display() -> str:
        # Never choose the host DISPLAY or reuse an existing X11 lock/socket.
        host = os.environ.get("DISPLAY", "").split(".")[0]
        for _ in range(128):
            number = 100 + secrets.randbelow(3900)
            display = f":{number}"
            if (display != host and not Path(f"/tmp/.X{number}-lock").exists()
                    and not Path(f"/tmp/.X11-unix/X{number}").exists()):
                return display
        raise DesktopError("Could not find a free virtual X server display number")

    def start(self) -> dict:
        with self._lock:
            if self._running():
                return self.status()
            self.stop()
            self._persistent_profiles = persistent_profile_enabled()
            self._commands = self._find_commands()
            missing = self._missing(self._commands)
            if missing:
                raise DesktopError("Missing virtual desktop dependencies: " + ", ".join(missing))
            self._root = Path(tempfile.mkdtemp(prefix="computeruser-display-", dir="/tmp"))
            self._display = self._choose_display()
            try:
                self._env = self._make_environment(self._root, self._display)
                authority = self._root / "Xauthority"
                authority.touch(mode=0o600)
                cookie = secrets.token_hex(16)
                # Cookie via stdin, not an argv visible to other users' process listings.
                self._run_raw(
                    [self._commands["xauth"], "-f", str(authority), "source", "-"],
                    data=f"add {self._display} MIT-MAGIC-COOKIE-1 {cookie}\n".encode(),
                    operation="create X authority",
                )
                with (self._root / "xvfb.log").open("wb") as log:
                    self._server = subprocess.Popen(
                        [self._commands["Xvfb"], self._display,
                         "-screen", "0", f"{self.width}x{self.height}x24",
                         "-nolisten", "tcp", "-noreset", "-nocursor", "-fbdir", str(self._root), "-auth", str(authority)],
                        env=self._env, cwd=self._env["HOME"],
                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                        stderr=log, start_new_session=True,
                    )
                self._await_ready()
                if "openbox" in self._commands:
                    process = self._spawn([self._commands["openbox"]])
                    self._wm = process.poll() is None
                else:
                    self._wm = False
                self.move(self.width // 2, self.height // 2)
                return self.status()
            except BaseException:
                self.stop()
                raise

    def _await_ready(self) -> None:
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            if self._server is None or self._server.poll() is not None:
                message = "Virtual X server exited during startup"
                if self._root:
                    try:
                        message += ": " + (self._root / "xvfb.log").read_text(errors="replace")[-400:].strip()
                    except OSError:
                        pass
                raise DesktopError(message)
            try:
                result = self._run_raw([self._commands["xdotool"], "getdisplaygeometry"],
                                       operation="check virtual display", timeout=0.6)
            except DesktopError:
                time.sleep(0.08)
                continue
            if (result.decode().strip() == f"{self.width} {self.height}"
                    and self._server.poll() is None):
                return
            time.sleep(0.08)
        raise DesktopError("Timed out waiting for the authenticated virtual display")

    def _require_running(self) -> None:
        if not self._running():
            raise DesktopError("Virtual desktop is not running. Start the session first.")

    def _run_raw(self, args: list[str], *, operation: str,
                 data: bytes | None = None, timeout: float = 6.0) -> bytes:
        if not self._env or not self._root or not self._display:
            raise DesktopError("Private desktop environment is not initialized")
        try:
            result = subprocess.run(args, input=data, capture_output=True,
                                    env=self._env, cwd=self._env["HOME"],
                                    timeout=timeout, check=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            # Do not include process arguments or stdin in errors (might be secrets).
            raise DesktopError(f"Could not {operation}: {type(exc).__name__}") from exc
        if result.returncode:
            raise DesktopError(f"Could not {operation} (exit code {result.returncode})")
        return result.stdout

    def _xdotool(self, *args: str, data: bytes | None = None,
                 timeout: float = 6.0) -> bytes:
        self._require_running()
        return self._run_raw([self._commands["xdotool"], *args],
                             operation="control virtual desktop", data=data,
                             timeout=timeout)

    def _point(self, x: int, y: int) -> None:
        if (type(x) is not int or type(y) is not int
                or not (0 <= x < self.width and 0 <= y < self.height)):
            raise DesktopError(f"Coordinates must be integers within {self.width}×{self.height}")

    @staticmethod
    def _button(button: str | int) -> str:
        if type(button) not in (str, int):
            raise DesktopError("Button must be left, middle, right, 1, 2 or 3")
        try:
            return str(_BUTTONS[button])
        except KeyError:
            raise DesktopError("Button must be left, middle, right, 1, 2 or 3") from None

    def move(self, x: int, y: int) -> None:
        with self._lock:
            self._point(x, y)
            self._xdotool("mousemove", str(x), str(y))
            self._cursor[:] = [x, y]

    def click(self, x: int, y: int, button: str | int = "left", count: int = 1) -> None:
        with self._lock:
            self._point(x, y)
            number = self._button(button)
            if type(count) is not int or not 1 <= count <= 3:
                raise DesktopError("Click count must be between 1 and 3")
            self._xdotool("mousemove", str(x), str(y), "click", "--repeat",
                          str(count), "--delay", "25", number)
            self._cursor[:] = [x, y]

    def button_down(self, x: int, y: int, button: str | int = "left") -> None:
        with self._lock:
            self._point(x, y)
            self._xdotool("mousemove", str(x), str(y), "mousedown", self._button(button))
            self._cursor[:] = [x, y]

    def button_up(self, x: int, y: int, button: str | int = "left") -> None:
        with self._lock:
            self._point(x, y)
            self._xdotool("mousemove", str(x), str(y), "mouseup", self._button(button))
            self._cursor[:] = [x, y]

    def drag(self, x1: int, y1: int, x2: int, y2: int,
             button: str | int = "left") -> None:
        with self._lock:
            self._point(x1, y1)
            self._point(x2, y2)
            number = self._button(button)
            try:
                self._xdotool("mousemove", str(x1), str(y1), "mousedown", number,
                              "sleep", "0.10", "mousemove", str(x2), str(y2),
                              "sleep", "0.10", "mouseup", number)
                self._cursor[:] = [x2, y2]
            except DesktopError:
                # Best effort: release the button if the chained command failed.
                if self._running():
                    try:
                        self._xdotool("mouseup", number)
                    except DesktopError:
                        pass
                raise

    def scroll(self, dx: int, dy: int) -> None:
        """Wheel steps. Positive dx moves right; positive dy moves down."""
        with self._lock:
            self._require_running()
            if any(type(n) is not int or not -100 <= n <= 100 for n in (dx, dy)):
                raise DesktopError("Scroll steps must be integers between -100 and 100")
            for amount, negative_button, positive_button in ((dx, 6, 7), (dy, 4, 5)):
                if amount:
                    self._xdotool("click", "--repeat", str(abs(amount)), "--delay", "12",
                                  str(positive_button if amount > 0 else negative_button))

    def type_text(self, text: str) -> None:
        with self._lock:
            if not isinstance(text, str) or "\0" in text or len(text) > 16000:
                raise DesktopError("Text must be a string (max. 16000 characters, no NUL)")
            self._require_running()
            if text:
                # Never place typed text in process argv or host clipboard.
                self._xdotool("type", "--clearmodifiers", "--delay", "0", "--file", "-",
                              data=text.encode("utf-8"), timeout=12.0)

    def key(self, combo: str) -> None:
        with self._lock:
            if not isinstance(combo, str) or len(combo) > 128 or not _KEY_PATTERN.fullmatch(combo):
                raise DesktopError("Expected X11 key combination (e.g. ctrl+l or Return)")
            self._xdotool("key", "--clearmodifiers", combo)

    def screenshot(self) -> bytes:
        with self._lock:
            self._require_running()
            if "import" in self._commands:
                command = [self._commands["import"]]
            else:
                command = [self._commands["magick"], "import"]
            png = self._run_raw([*command, "-window", "root", "-silent", "png:-"],
                                operation="capture virtual desktop", timeout=8.0)
            if not png.startswith(_PNG):
                raise DesktopError("Virtual desktop capture did not return a PNG")
            return png

    def _spawn(self, args: list[str]) -> subprocess.Popen:
        self._require_running()
        assert self._env is not None
        # Any process launched here forms its own process group for cleanup.
        try:
            process = subprocess.Popen(args, env=self._env, cwd=self._env["HOME"],
                                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                       stderr=subprocess.DEVNULL, start_new_session=True)
        except OSError as exc:
            raise DesktopError(f"Could not start application: {type(exc).__name__}") from exc
        # Keep handles to active processes and discard exited short-lived ones.
        self._apps = [item for item in self._apps if item.poll() is None]
        self._apps.append(process)
        return process

    def _browser_arguments(self, app: str, executable: str, args: list[str]) -> list[str]:
        assert self._root is not None
        browser = identify_browser(app, executable)
        if browser is None:
            return args
        family, product = browser
        firefox = family == "firefox"
        try:
            profile = browser_profile(self._root, product, persistent=self._persistent_profiles)
        except (OSError, ProfileError) as exc:
            raise DesktopError(f"Cannot prepare isolated browser profile: {exc}") from exc
        for arg in args:
            flag = arg.lower().split("=", 1)[0].lstrip("-")
            if arg.startswith("-") and (
                flag in {"p", "profile", "profilemanager", "user-data-dir", "profile-directory",
                         "no-remote", "new-instance", "no-sandbox", "disable-setuid-sandbox"}
                or flag.startswith("remote-debugging")
                or (firefox and arg.startswith("-P"))
            ):
                raise DesktopError("Browser profile, remote debugging and sandbox flags are managed by ComputerUser")
        if firefox:
            return ["--no-remote", "--new-instance", "--profile", str(profile), *args]
        return [f"--user-data-dir={profile}", "--no-first-run", "--no-default-browser-check", *args]

    def launch(self, app: str, args: Sequence[str] = ()) -> dict:
        """Launch an approved executable. The controller must enforce an allowlist."""
        with self._lock:
            self._require_running()
            if not isinstance(app, str) or not app or "\0" in app or app.startswith("-"):
                raise DesktopError("Application must be a valid executable name")
            if not isinstance(args, (list, tuple)) or len(args) > 32 or any(
                not isinstance(arg, str) or "\0" in arg or len(arg) > 4096 for arg in args
            ):
                raise DesktopError("Application arguments must be a list of strings (max. 32)")
            assert self._env is not None
            executable = shutil.which(app, path=self._env["PATH"])
            if not executable:
                raise DesktopError(f"Application not found: {Path(app).name}")
            executable = os.path.abspath(executable)
            arguments = self._browser_arguments(app, executable, list(args))
            process = self._spawn([executable, *arguments])
            return {"app": Path(app).name, "pid": process.pid}

    @staticmethod
    def _terminate(process: subprocess.Popen) -> None:
        if process.poll() is not None:
            return
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            process.wait(timeout=1.5)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            try:
                process.wait(timeout=1.5)
            except subprocess.TimeoutExpired:
                pass

    def stop(self) -> None:
        with self._lock:
            # First stop owned apps (never kill all processes matching any name),
            # then terminate their dedicated server and destroy the profile/cookie.
            for process in reversed(self._apps):
                self._terminate(process)
            self._apps.clear()
            if self._server is not None:
                self._terminate(self._server)
            self._server = None
            if self._root is not None:
                shutil.rmtree(self._root, ignore_errors=True)
            self._root = None
            self._display = None
            self._env = None
            self._wm = False
