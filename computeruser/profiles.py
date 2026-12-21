"""Opt-in browser profile storage, separate from the host's browser profiles.

Only the human installer configures persistence. Desktop teardown still
removes the session's private HOME, runtime, sockets and display credentials.
"""
from __future__ import annotations

import os
from pathlib import Path
import stat


class ProfileError(RuntimeError):
    pass


def profile_setting(config_home: Path | None = None) -> Path:
    base = config_home if config_home is not None else Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "computeruser" / "persistent-browser-profile"


def _private_directory(path: Path) -> Path:
    path.mkdir(mode=0o700, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ProfileError(f"Unsafe ComputerUser profile directory: {path}")
    return path


def enable_persistent_profile(config_home: Path | None = None) -> None:
    marker = profile_setting(config_home)
    marker.parent.parent.mkdir(parents=True, exist_ok=True)
    _private_directory(marker.parent)
    if persistent_profile_enabled(config_home):
        return
    try:
        fd = os.open(marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(b"enabled\n")
    except OSError as exc:
        raise ProfileError(f"Unable to enable persistent profiles: {exc}") from exc


def persistent_profile_enabled(config_home: Path | None = None) -> bool:
    marker = profile_setting(config_home)
    try:
        fd = os.open(marker, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise ProfileError("Cannot safely read browser profile setting") from exc
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ProfileError("Unsafe browser profile setting")
        if stream.read(32) != b"enabled\n":
            raise ProfileError("Unknown browser profile setting")
    return True


# Do not share a persistent profile between distinct browser products.
_BROWSERS = {
    "firefox": ("firefox", "firefox"), "firefox-esr": ("firefox", "firefox-esr"),
    "librewolf": ("firefox", "librewolf"), "waterfox": ("firefox", "waterfox"),
    "chromium": ("chromium", "chromium"), "chromium-browser": ("chromium", "chromium"),
    "google-chrome": ("chromium", "google-chrome"), "google-chrome-stable": ("chromium", "google-chrome"),
    "brave": ("chromium", "brave"), "brave-browser": ("chromium", "brave"),
    "vivaldi": ("chromium", "vivaldi"), "opera": ("chromium", "opera"),
    "microsoft-edge": ("chromium", "microsoft-edge"),
}


def identify_browser(app: str, executable: str):
    for name in (Path(app).name.lower(), Path(executable).name.lower(), Path(executable).resolve().name.lower()):
        if name in _BROWSERS:
            return _BROWSERS[name]
    return None


def browser_profile(session_root: Path, product: str, *, persistent: bool, data_home: Path | None = None) -> Path:
    if product not in {item[1] for item in _BROWSERS.values()}:
        raise ProfileError("Unrecognized browser profile")
    if persistent:
        base = data_home if data_home is not None else Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
        base.mkdir(parents=True, exist_ok=True)
        root = _private_directory(base / "computeruser")
        profiles = _private_directory(root / "browser-profiles")
        # Never put persistent browser data under a temporary desktop tree.
        if profiles.resolve().is_relative_to(session_root.resolve()):
            raise ProfileError("Persistent profiles cannot be stored inside the session")
    else:
        profiles = _private_directory(session_root / "browser-profiles")
    return _private_directory(profiles / product)
