"""Profile persistence tests without starting browsers or touching user files."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, Mock
import os

from computeruser.desktop import Desktop
from computeruser.wayland import WaylandDesktop
from computeruser.profiles import (browser_profile, enable_persistent_profile, persistent_profile_enabled,
                                   ProfileError, profile_setting, identify_browser)


class ProfileTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.config = self.root / "config"
        self.data = self.root / "data"

    def test_persistence_requires_opt_in(self):
        self.assertFalse(persistent_profile_enabled(self.config))
        enable_persistent_profile(self.config)
        enable_persistent_profile(self.config)
        self.assertTrue(persistent_profile_enabled(self.config))
        self.assertEqual(profile_setting(self.config).stat().st_mode & 0o777, 0o600)

    def test_session_cleanup_survives_only_with_opt_in(self):
        with patch.dict(os.environ, {"XDG_DATA_HOME": str(self.data), "XDG_CONFIG_HOME": str(self.config)}):
            for cls in (Desktop, WaylandDesktop):
                for persistent in (False, True):
                    with self.subTest(backend=cls.__name__, persistent=persistent):
                        desktop = cls()
                        desktop._root = self.root / f"{cls.__name__}-{persistent}"
                        desktop._root.mkdir(mode=0o700)
                        profile = browser_profile(desktop._root, "librewolf", persistent=persistent)
                        (profile / "test-session").write_text("dummy test data")
                        self.assertEqual(profile.stat().st_mode & 0o777, 0o700)
                        desktop.stop()
                        self.assertEqual(profile.exists(), persistent)
                        if persistent:
                            new_root = self.root / "new-session"
                            new_root.mkdir(exist_ok=True)
                            self.assertEqual(browser_profile(new_root, "librewolf", persistent=True), profile)
                            self.assertEqual((profile / "test-session").read_text(), "dummy test data")
                            self.assertNotEqual(browser_profile(new_root, "firefox", persistent=True), profile)

    def test_symlink_and_insecure_profile_rejected(self):
        session = self.root / "session"
        session.mkdir()
        target = self.root / "other"
        target.mkdir()
        profile = browser_profile(session, "librewolf", persistent=True, data_home=self.data)
        profile.rmdir()
        profile.symlink_to(target, target_is_directory=True)
        with self.assertRaises(ProfileError):
            browser_profile(session, "librewolf", persistent=True, data_home=self.data)
        profile.unlink()
        profile.mkdir(mode=0o755)
        with self.assertRaises(ProfileError):
            browser_profile(session, "librewolf", persistent=True, data_home=self.data)

    def test_browser_arguments_use_dedicated_persistent_profile(self):
        with patch.dict(os.environ, {"XDG_DATA_HOME": str(self.data)}):
            desktop = Desktop()
            desktop._root = self.root / "x11"
            desktop._root.mkdir()
            desktop._persistent_profiles = True
            args = desktop._browser_arguments("librewolf", "/usr/bin/librewolf", [])
            self.assertEqual(Path(args[3]), self.data / "computeruser/browser-profiles/librewolf")
            wayland = WaylandDesktop()
            wayland._root = self.root / "wayland"
            (wayland._root / "home").mkdir(parents=True)
            wayland._env = {"PATH": "/usr/bin"}
            wayland._persistent_profiles = True
            proc = Mock()
            proc.poll.return_value = None
            with patch.object(wayland, "_ensure_running"), patch("computeruser.wayland.shutil.which", return_value="/usr/bin/librewolf"), patch("computeruser.wayland.subprocess.Popen", return_value=proc) as popen:
                wayland.launch("librewolf")
                self.assertEqual(Path(popen.call_args.args[0][4]), Path(args[3]))
        self.assertEqual(identify_browser("firefox", "/usr/bin/firefox"), ("firefox", "firefox"))
