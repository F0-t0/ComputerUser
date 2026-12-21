"""Private event-driven shortcut; no real desktop or daemon needed."""
import io
import os
from pathlib import Path
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from computeruser import cli
from computeruser.ipc import IPCError
from computeruser.tray_shortcut import ShortcutListener, send_toggle


class ShortcutTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)

    def test_delivery_and_cleanup(self):
        listener = ShortcutListener(self.directory)
        self.addCleanup(listener.close)
        self.assertTrue(send_toggle(self.directory))
        self.assertTrue(send_toggle(self.directory))
        self.assertEqual(listener.drain(), 2)
        self.assertEqual(listener.drain(), 0)
        listener.close()
        self.assertFalse(send_toggle(self.directory))

    def test_invalid_payload_ignored(self):
        listener = ShortcutListener(self.directory)
        self.addCleanup(listener.close)
        fd = os.open(listener.path, os.O_WRONLY | os.O_NONBLOCK)
        try:
            os.write(fd, b"viewer-toggle-not-a-command other-command")
        finally:
            os.close(fd)
        self.assertEqual(listener.drain(), 0)

    def test_missing_and_stale_pipe(self):
        self.assertFalse(send_toggle(self.directory))
        path = self.directory / "tray-shortcut.fifo"
        os.mkfifo(path, 0o600)
        self.assertFalse(send_toggle(self.directory))
        listener = ShortcutListener(self.directory)
        self.addCleanup(listener.close)
        self.assertTrue(send_toggle(self.directory))
        self.assertEqual(listener.drain(), 1)

    def test_refuse_non_pipe(self):
        path = self.directory / "tray-shortcut.fifo"
        path.write_text("do not remove")
        with self.assertRaises(IPCError):
            ShortcutListener(self.directory)
        with self.assertRaises(IPCError):
            send_toggle(self.directory)
        self.assertEqual(path.read_text(), "do not remove")

    def test_cli_does_not_contact_daemon_on_delivery(self):
        listener = ShortcutListener(self.directory)
        self.addCleanup(listener.close)
        with patch.dict(os.environ, {"COMPUTERUSER_RUNTIME_DIR": str(self.directory)}), patch("computeruser.cli.ipc.request") as request, redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["viewer-toggle"]), 0)
            request.assert_not_called()
        self.assertEqual(listener.drain(), 1)

    def test_cli_fallback_and_custom_socket(self):
        with patch.dict(os.environ, {"COMPUTERUSER_RUNTIME_DIR": str(self.directory)}), patch("computeruser.cli.ipc.request", return_value={}) as request, redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["viewer-toggle"]), 0)
            request.assert_called_once_with("human.viewer_toggle", {}, socket_path=None)
            request.reset_mock()
            listener = ShortcutListener(self.directory)
            self.addCleanup(listener.close)
            self.assertEqual(cli.main(["--socket", "/tmp/other-control.sock", "viewer-toggle"]), 0)
            request.assert_called_once_with("human.viewer_toggle", {}, socket_path=Path("/tmp/other-control.sock"))
            self.assertEqual(listener.drain(), 0)
