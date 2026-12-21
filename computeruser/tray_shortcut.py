"""Private, event-driven shortcut pipe for the local human UI.

The tray owns the listener under its exclusive process lock. This channel
accepts two fixed viewer notifications, never shell commands, secrets, or agent input.
Linux FIFO notifications require no daemon request or polling.
"""
from __future__ import annotations

import errno
import os
from pathlib import Path
import stat

from .ipc import IPCError, ensure_private_dir, runtime_dir

MESSAGE = b"\x01"
OPEN_MESSAGE = b"\x02"
_FLAGS = os.O_NONBLOCK | os.O_NOFOLLOW | os.O_CLOEXEC


def _path(directory: Path | None = None) -> Path:
    return ensure_private_dir(directory if directory is not None else runtime_dir()) / "tray-shortcut.fifo"


def _validate(info, path: Path) -> None:
    if not stat.S_ISFIFO(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise IPCError(f"Unsafe tray shortcut pipe: {path}")


def _check_pipe(path: Path) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    _validate(info, path)
    return True


def _send(message: bytes, directory: Path | None = None) -> bool:
    """Return True once delivered, False only for a missing/stale listener.

    Never retry through the daemon after a successful send: that would toggle
    twice. A custom daemon socket is handled separately by the CLI.
    """
    path = _path(directory)
    if not _check_pipe(path):
        return False
    try:
        fd = os.open(path, os.O_WRONLY | _FLAGS)
    except OSError as exc:
        if exc.errno in (errno.ENOENT, errno.ENXIO):
            return False
        raise IPCError(f"Cannot open tray shortcut: {exc}") from exc
    try:
        _validate(os.fstat(fd), path)
        try:
            if os.write(fd, message) != len(message):
                raise IPCError("Incomplete tray shortcut notification")
        except BrokenPipeError:
            return False  # The old tray closed before anything was delivered.
    finally:
        os.close(fd)
    return True


def send_toggle(directory: Path | None = None) -> bool:
    return _send(MESSAGE, directory)


def send_open(directory: Path | None = None) -> bool:
    return _send(OPEN_MESSAGE, directory)


class ShortcutListener:
    """Call only from the tray after acquiring its exclusive lock."""

    def __init__(self, directory: Path | None = None):
        self.path = _path(directory)
        if _check_pipe(self.path):
            # A stale FIFO is harmless, but refuse to reuse a live listener.
            try:
                probe = os.open(self.path, os.O_WRONLY | _FLAGS)
            except OSError as exc:
                if exc.errno != errno.ENXIO:
                    raise
            else:
                os.close(probe)
                raise IPCError("Tray shortcut listener is already running")
        else:
            os.mkfifo(self.path, mode=0o600)
        # Linux permits O_RDWR for a FIFO; keeping our own write end open means
        # QSocketNotifier is triggered only by data, not a client disconnect.
        self.fd = os.open(self.path, os.O_RDWR | _FLAGS)
        try:
            info = os.fstat(self.fd)
            _validate(info, self.path)
            self.identity = (info.st_dev, info.st_ino)
        except BaseException:
            os.close(self.fd)
            raise

    def fileno(self) -> int:
        return self.fd

    def drain_commands(self) -> bytes:
        """Read fixed notification bytes, ignoring everything else."""
        commands = bytearray()
        for _ in range(16):
            try:
                data = os.read(self.fd, 4096)
            except BlockingIOError:
                break
            if not data:
                break
            commands.extend(value for value in data if value in (MESSAGE[0], OPEN_MESSAGE[0]))
        return bytes(commands)

    def drain(self) -> int:
        return self.drain_commands().count(MESSAGE)

    def close(self) -> None:
        if self.fd < 0:
            return
        os.close(self.fd)
        self.fd = -1
        try:
            info = self.path.lstat()
            if (info.st_dev, info.st_ino) == self.identity:
                self.path.unlink()
        except FileNotFoundError:
            pass
