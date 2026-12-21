"""Host IPC adapter tests without touching the actual compositor."""
import json
import unittest
from types import SimpleNamespace
from computeruser.workspaces import HyprlandWorkspace, WorkspaceError, TITLE, WORKSPACE


class FakeHyprland:
    def __init__(self, modern=True):
        self.modern = modern
        self.client = {"pid": 42, "title": TITLE, "address": "0xab12", "workspace": {"name": "1"}}
        self.clients = [self.client, {"pid": 9, "title": "Browser", "address": "0xcc", "workspace": {"name": "1"}}]
        self.monitors = [{"focused": True, "specialWorkspace": {"name": ""}}]
        self.commands = []

    def __call__(self, cmd, **kwargs):
        self.commands.append(cmd)
        if cmd[1] == "-j":
            response = {"version": {"version": "0.57.2" if self.modern else "0.54.0"},
                        "clients": self.clients, "monitors": self.monitors}[cmd[2]]
            return SimpleNamespace(returncode=0, stdout=json.dumps(response))
        dispatch = " ".join(cmd[2:])
        if "window.move" in dispatch or "movetoworkspacesilent" in dispatch:
            assert "address:0xab12" in dispatch
            self.client["workspace"]["name"] = WORKSPACE
        elif "toggle_special" in dispatch or "togglespecialworkspace" in dispatch:
            self.monitors[0]["specialWorkspace"]["name"] = "" if self.monitors[0]["specialWorkspace"]["name"] else WORKSPACE
        elif "fullscreen" in dispatch:
            assert "address:0xab12" in dispatch
        else:
            raise AssertionError(dispatch)
        return SimpleNamespace(returncode=0, stdout="ok")


class WorkspaceTests(unittest.TestCase):
    def test_open_toggle_and_hide(self):
        fake = FakeHyprland()
        adapter = HyprlandWorkspace(runner=fake, pid=42)
        self.assertTrue(adapter.open())
        self.assertEqual(fake.client["workspace"]["name"], WORKSPACE)
        self.assertTrue(adapter.open())  # idempotent while visible
        self.assertFalse(adapter.toggle())
        self.assertTrue(adapter.toggle())
        self.assertFalse(adapter.hide())
        self.assertFalse(adapter.hide())
        self.assertEqual(sum("hl.dsp.window.fullscreen" in " ".join(c) for c in fake.commands), 1)

    def test_legacy_dispatch(self):
        fake = FakeHyprland(modern=False)
        adapter = HyprlandWorkspace(runner=fake, pid=42)
        self.assertTrue(adapter.open())
        self.assertFalse(adapter.hide())
        self.assertIn("movetoworkspacesilent", [c[2] for c in fake.commands])
        self.assertNotIn("fullscreen", [c[2] for c in fake.commands])

    def test_foreign_window_in_special_workspace_not_moved_or_hidden(self):
        fake = FakeHyprland()
        fake.clients[1]["workspace"]["name"] = WORKSPACE
        adapter = HyprlandWorkspace(runner=fake, pid=42)
        with self.assertRaises(WorkspaceError):
            adapter.open()
        self.assertTrue(all(c[1] == "-j" for c in fake.commands))

    def test_cannot_toggle_on_wrong_monitor(self):
        fake = FakeHyprland()
        adapter = HyprlandWorkspace(runner=fake, pid=42)
        adapter.open()
        fake.monitors[0]["focused"] = False
        fake.monitors.append({"focused": True, "specialWorkspace": {"name": ""}})
        with self.assertRaises(WorkspaceError):
            adapter.hide()
        self.assertTrue(adapter.visible())
