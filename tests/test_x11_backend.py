"""Validate the Xvfb backend without any physical or virtual host display."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from computeruser.desktop import Desktop, DesktopError


class X11Tests(unittest.TestCase):
    def test_no_host_environment(self):
        d = Desktop()
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
            'DISPLAY': ':1', 'WAYLAND_DISPLAY': 'wayland-1', 'SSH_AUTH_SOCK': '/host/ssh',
            'DBUS_SESSION_BUS_ADDRESS': 'unix:path=/host/bus', 'COMPUTERUSER_TOKEN': 'example'
        }):
            env = d._make_environment(Path(tmp), ':555')
            self.assertEqual(env['DISPLAY'], ':555')
            self.assertNotIn('WAYLAND_DISPLAY', env)
            self.assertNotIn('SSH_AUTH_SOCK', env)
            self.assertNotIn('COMPUTERUSER_TOKEN', env)
            self.assertNotEqual(env['DBUS_SESSION_BUS_ADDRESS'], os.environ['DBUS_SESSION_BUS_ADDRESS'])
    def test_stopped_fails_closed(self):
        d = Desktop()
        with self.assertRaises(DesktopError): d.screenshot()
        with self.assertRaises(DesktopError): d.click(1, 1)
    def test_commands_use_stdin_and_private_backend(self):
        d = Desktop()
        with patch.object(d, '_running', return_value=True), patch.object(d, '_xdotool') as cmd:
            d.type_text('example text')
            self.assertEqual(cmd.call_args.kwargs['data'], b'example text')
            self.assertNotIn('example text', cmd.call_args.args)
            d.move(1, 3)
            cmd.assert_called_with('mousemove', '1', '3')
            with self.assertRaises(DesktopError): d.click(99999, 0)
    def test_missing_dependency(self):
        d = Desktop()
        with patch.object(d, '_find_commands', return_value={}):
            with self.assertRaises(DesktopError): d.start()
        self.assertFalse(d.status()['running'])


if __name__ == '__main__': unittest.main()
