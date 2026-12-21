import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from computeruser.framebuffer import read_frame, FramebufferError


def xwd(width=2, height=2, bpp=32):
    name = b'Xvfb test\0'
    stride = width * 4
    header = [100+len(name),7,2,24,width,height,0,0 if sys.byteorder=='little' else 1,32,0,32,bpp,stride,4,0xff0000,0xff00,0xff,8,256,1,width,height,0,0,0]
    pixels = bytes(range(stride * height))
    return struct.pack('>25I', *header) + name + bytes(12) + pixels, pixels


class FramebufferTests(unittest.TestCase):
    def test_native_rgb32_frame(self):
        data, pixels = xwd()
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'Xvfb_screen0'
            path.write_bytes(data)
            result = read_frame(path)
            self.assertEqual((result.width, result.height, result.stride), (2,2,8))
            self.assertEqual(result.pixels, pixels)
    def test_bad_format_and_truncation(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'Xvfb_screen0'
            for data in (xwd(bpp=16)[0], xwd()[0][:-1], b'bad'):
                path.write_bytes(data)
                with self.assertRaises(FramebufferError): read_frame(path)
    def test_reject_unsafe_directory_and_symlink(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            path = base / 'Xvfb_screen0'
            other = base / 'other'
            other.write_bytes(xwd()[0]); path.symlink_to(other)
            with self.assertRaises(FramebufferError): read_frame(path)
            path.unlink(); path.write_bytes(xwd()[0]); base.chmod(0o755)
            with self.assertRaises(FramebufferError): read_frame(path)


if __name__ == '__main__': unittest.main()
