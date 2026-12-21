"""Pure Python tests: never start/drive a real compositor during unit tests."""
import os
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, Mock

from computeruser.wayland import (
    WaylandDesktop, WaylandError, _PrivateRFB, _key_command, _safe_environment,
)


class FakeSocket:
    def __init__(self, inbound):
        self.inbound = bytearray(inbound)
        self.sent = bytearray()
        self.closed = False

    def recv(self, n):
        # Force short reads to test framing; no real sockets needed in the test sandbox.
        n = min(n, 3)
        part = self.inbound[:n]
        del self.inbound[:n]
        return bytes(part)

    def sendall(self, part):
        self.sent.extend(part)

    def close(self):
        self.closed = True


class PrivateRFBTests(unittest.TestCase):
    def run_exchange(self, version=b"RFB 003.008\n", dimensions=(1280, 800), expected_error=None):
        name = b"Test isolated desktop"
        server_init = struct.pack("!HH16sI", *dimensions, b"", len(name)) + name
        security = struct.pack("!I", 1) if version == b"RFB 003.003\n" else b"\x01\x01"
        if version == b"RFB 003.008\n":
            security += b"\x00\x00\x00\x00"
        fake = FakeSocket(version + security + server_init)
        client = _PrivateRFB.__new__(_PrivateRFB)
        client.sock = fake
        if expected_error is None:
            client._handshake((1280, 800))
            client.pointer(23, 42, 4)
            expected = version + (b"\x01" if version != b"RFB 003.003\n" else b"") + b"\x01" + struct.pack("!BBHH", 5, 4, 23, 42)
            self.assertEqual(bytes(fake.sent), expected)
            self.assertFalse(fake.inbound)
            client.close()
            self.assertTrue(fake.closed)
        else:
            with self.assertRaisesRegex(WaylandError, expected_error):
                client._handshake((1280, 800))

    def test_rfb38(self):
        self.run_exchange()

    def test_rfb37(self):
        self.run_exchange(version=b"RFB 003.007\n")

    def test_rfb33(self):
        self.run_exchange(version=b"RFB 003.003\n")

    def test_wrong_size(self):
        self.run_exchange(dimensions=(1, 2), expected_error="Private output size")

    def test_public_file_rejected(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "input.sock"
            path.write_text("not a socket")
            with self.assertRaisesRegex(WaylandError, "unsafe"):
                _PrivateRFB(path, (1280, 800))

    def test_unprotected_socket_rejected(self):
        import stat
        path = Mock()
        path.parent.stat.return_value = Mock(st_mode=stat.S_IFDIR | 0o700, st_uid=os.getuid())
        path.lstat.return_value = Mock(st_mode=stat.S_IFSOCK | 0o666, st_uid=os.getuid())
        with patch("computeruser.wayland.socket.socket") as sock:
            with self.assertRaisesRegex(WaylandError, "unsafe"):
                _PrivateRFB(path, (1280, 800))
            sock.assert_not_called()


class WaylandTests(unittest.TestCase):
    def test_host_environment_not_inherited(self):
        with patch.dict(os.environ, {
            "DISPLAY": ":1", "WAYLAND_DISPLAY": "wayland-7", "SWAYSOCK": "/host/sway",
            "DBUS_SESSION_BUS_ADDRESS": "unix:path=/host/bus", "XAUTHORITY": "/host/xauthority",
            "COMPUTERUSER_TOKEN": "secret", "SSH_AUTH_SOCK": "/host/auth", "HOME": "/host/home",
        }):
            env = _safe_environment(Path("/private/home"), Path("/private/runtime"))
        for name in ("DISPLAY", "WAYLAND_DISPLAY", "SWAYSOCK", "XAUTHORITY", "COMPUTERUSER_TOKEN", "SSH_AUTH_SOCK"):
            self.assertNotIn(name, env)
        self.assertEqual(env["HOME"], "/private/home")
        self.assertEqual(env["XDG_RUNTIME_DIR"], "/private/runtime")
        self.assertEqual(env["DBUS_SESSION_BUS_ADDRESS"], "unix:path=/private/runtime/private-dbus-unavailable")
        self.assertEqual(env["WLR_BACKENDS"], "headless")
        self.assertEqual(env["GDK_BACKEND"], "wayland")

    def test_shortcut(self):
        self.assertEqual(_key_command("Ctrl+Shift+S"), ["-M", "ctrl", "-M", "shift", "-k", "s", "-m", "shift", "-m", "ctrl"])
        self.assertEqual(_key_command("alt+F4"), ["-M", "alt", "-k", "F4", "-m", "alt"])
        self.assertEqual(_key_command("PageDown"), ["-k", "Page_Down"])
        for combo in ("", "ctrl++a", "-M", "ctrl+ctrl+z", "a+ctrl", "x+y", "ctrl+--foo"):
            with self.subTest(combo=combo), self.assertRaises(WaylandError):
                _key_command(combo)

    def test_missing_dependencies(self):
        desktop = WaylandDesktop()
        with patch("computeruser.wayland.shutil.which", return_value=None):
            self.assertEqual(desktop.status()["missing_dependencies"], ["sway", "wayvnc", "grim", "wtype"])
            with self.assertRaisesRegex(WaylandError, "missing dependencies"):
                desktop.start()
        self.assertFalse(desktop.status()["running"])
        self.assertFalse(desktop.status()["sandboxed"])

    def test_inactive_input_fails(self):
        desktop = WaylandDesktop()
        with self.assertRaisesRegex(WaylandError, "not running"):
            desktop.move(1, 1)
        with self.assertRaisesRegex(WaylandError, "Coordinates"):
            desktop.move(1280, 1)
        for action in (desktop.screenshot, lambda: desktop.type_text("hello"), lambda: desktop.key("Ctrl+S"), lambda: desktop.launch("firefox")):
            with self.assertRaisesRegex(WaylandError, "not running"):
                action()

    def test_pointer_masks(self):
        desktop = WaylandDesktop()
        sender = Mock()
        with patch.object(desktop, "_ensure_running"), patch.object(desktop, "_rfb", sender):
            desktop.click(12, 24, "right")
            desktop.scroll(1, -1)
        self.assertEqual([call.args for call in sender.pointer.call_args_list], [
            (12, 24, 0), (12, 24, 4), (12, 24, 0), (12, 24, 64), (12, 24, 0), (12, 24, 8), (12, 24, 0),
        ])


if __name__ == "__main__":
    unittest.main()
