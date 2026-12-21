"""Host detection and backend selection, independent of desktop window manager."""
from __future__ import annotations
import os
import shutil


def host_info() -> dict:
    desktop = os.environ.get("XDG_CURRENT_DESKTOP", "unknown")
    return {
        "desktop": desktop,
        "session_type": os.environ.get("XDG_SESSION_TYPE", "wayland" if os.environ.get("WAYLAND_DISPLAY") else "x11" if os.environ.get("DISPLAY") else "unknown"),
        "hyprland": bool(os.environ.get("HYPRLAND_INSTANCE_SIGNATURE")) or "hyprland" in desktop.lower(),
        "tray": "StatusNotifierItem / Qt (requires a tray host)",
        "shared_desktop_supported": False,
        "backend_executables": {name: bool(shutil.which(name)) for name in ("sway", "wayvnc", "grim", "wtype", "Xvfb", "xdotool", "xauth", "magick", "import", "openbox")},
    }


def create_desktop(backend: str, width: int, height: int):
    if backend == "wayland":
        from .wayland import WaylandDesktop
        return WaylandDesktop(width=width, height=height)
    if backend == "x11":
        from .desktop import Desktop
        return Desktop(width=width, height=height)
    if backend == "auto":
        # Prefer dedicated native Wayland only when all required binaries exist.
        if all(shutil.which(name) for name in ("sway", "wayvnc", "grim", "wtype")):
            from .wayland import WaylandDesktop
            return WaylandDesktop(width=width, height=height)
        from .desktop import Desktop
        return Desktop(width=width, height=height)
    raise ValueError("Backend must be auto, wayland or x11")
