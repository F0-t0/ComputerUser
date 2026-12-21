"""Read the private Xvfb XWD framebuffer for a low-latency local viewer.

No network, no host display and no subprocess per frame. Unsupported pixel
formats fail closed so the caller can fall back to PNG captures.
"""
from __future__ import annotations
import os
import stat
import struct
import sys
from pathlib import Path
from dataclasses import dataclass


@dataclass(frozen=True)
class Frame:
    width: int
    height: int
    stride: int
    pixels: bytes


class FramebufferError(RuntimeError):
    pass


def read_frame(path: str | Path) -> Frame:
    path = Path(path)
    if path.name != 'Xvfb_screen0':
        raise FramebufferError('Unexpected framebuffer filename')
    try:
        parent = path.parent.lstat()
        if not stat.S_ISDIR(parent.st_mode) or parent.st_uid != os.getuid() or parent.st_mode & 0o077:
            raise FramebufferError('Unsafe framebuffer directory')
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
                raise FramebufferError('Unsafe framebuffer file')
            header = os.pread(fd, 100, 0)
            if len(header) != 100:
                raise FramebufferError('Incomplete XWD header')
            h = struct.unpack('>25I', header)
            header_size, version, fmt, depth, width, height, xoffset, byteorder = h[:8]
            bpp, stride = h[11:13]
            red, green, blue = h[14:17]
            colors = h[19]
            # Native RGB32 is exactly the Xvfb default visual, with unused alpha.
            if (version != 7 or fmt != 2 or depth != 24 or bpp != 32 or xoffset != 0
                    or byteorder != (0 if sys.byteorder == 'little' else 1)
                    or (red, green, blue) != (0xff0000, 0xff00, 0xff)
                    or not 1 <= width <= 3840 or not 1 <= height <= 2160
                    or not width * 4 <= stride <= width * 4 + 128
                    or not 100 <= header_size <= 8192 or colors > 65536):
                raise FramebufferError('Unsupported XWD pixel format')
            offset = header_size + colors * 12
            size = stride * height
            if info.st_size < offset + size:
                raise FramebufferError('Incomplete XWD frame')
            pixels = os.pread(fd, size, offset)
            if len(pixels) != size:
                raise FramebufferError('Incomplete XWD pixels')
            return Frame(width, height, stride, pixels)
        finally:
            os.close(fd)
    except OSError as exc:
        raise FramebufferError(f'Framebuffer unavailable: {exc.strerror}') from exc
