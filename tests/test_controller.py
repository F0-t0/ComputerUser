"""Exercise the full permission state machine without touching a real desktop."""
import base64
import os
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from computeruser.daemon import Controller, ControlError
from computeruser.ipc import read_agent_token, token_path, IPCError, ensure_private_dir
from computeruser.mcp import MCPServer

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + struct.pack(">II", 1280, 800)


class FakeDesktop:
    def __init__(self):
        self.running = False
        self.actions = []
    def start(self): self.running = True
    def stop(self): self.running = False
    def status(self): return {"running": self.running, "width": 1280, "height": 800, "backend": "fake"}
    def screenshot(self): return PNG
    def move(self, *args): self.actions.append(("move", args))
    def button_down(self,*args): self.actions.append(("down",args))
    def button_up(self,*args): self.actions.append(("up",args))
    def viewer_framebuffer(self): return "/test/Xvfb_screen0"
    def click(self, *args): self.actions.append(("click", args))
    def drag(self, *args): self.actions.append(("drag", args))
    def scroll(self, *args): self.actions.append(("scroll", args))
    def key(self, *args): self.actions.append(("key", args))
    def type_text(self, *args): self.actions.append(("type", args))
    def launch(self, *args): self.actions.append(("launch", args)); return {"pid": 1}


class ControllerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "control.sock"
        self.desktop = FakeDesktop()
        self.c = Controller(self.path, lambda *_: self.desktop)
    def tearDown(self):
        self.c.close()
        self.tmp.cleanup()
    def human(self, op, **params): return self.c.dispatch({"method": "human." + op, "params": params})
    def agent(self, op, **params): return self.c.dispatch({"method": "agent." + op, "params": params, "token": self.c.token})
    def authorize(self):
        self.human("start")
        self.human("enable_agent")
    def test_explicit_authorization_and_revoke(self):
        self.assertEqual(self.human("status")["state"], "stopped")
        self.assertEqual(self.human("start")["state"], "ready")
        with self.assertRaises(ControlError): self.agent("status")
        self.human("enable_agent")
        token = self.c.token
        self.assertEqual(read_agent_token(self.path), token)
        self.assertEqual(token_path(self.path).stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.agent("status")["state"], "active")
        self.human("revoke")
        self.assertFalse(token_path(self.path).exists())
        with self.assertRaises(ControlError): self.c.dispatch({"method": "agent.status", "token": token})
    def test_takeover_blocks_pixels_and_actions_until_explicit_resume(self):
        self.authorize()
        self.assertEqual(base64.b64decode(self.agent("screenshot")["data"]), PNG)
        self.agent("request_takeover", reason="Please sign in")
        self.assertEqual(self.agent("status")["state"], "takeover")
        with self.assertRaises(ControlError): self.agent("screenshot")
        with self.assertRaises(ControlError): self.agent("click", x=1, y=2)
        with self.assertRaises(ControlError): self.human("resume")
        self.human("type", text="private-example")
        self.assertEqual(self.desktop.actions[-1], ("type", ("private-example",)))
        self.human("finish_takeover")
        self.assertEqual(self.human("status")["state"], "paused")
        with self.assertRaises(ControlError): self.agent("screenshot")
        self.human("resume")
        self.agent("click", x=45, y=36)
        self.assertEqual(self.desktop.actions[-1], ("click", (45, 36, "left")))
        self.assertNotIn("private-example", str(self.human("activity")))
    def test_sensitive_approval_pauses_until_review_and_resume(self):
        self.authorize()
        self.assertEqual(self.agent("request_approval", action="Publish test post")["status"], "pending")
        with self.assertRaises(ControlError): self.human("resume")
        with self.assertRaises(ControlError): self.agent("click", x=1, y=1)
        self.human("approval_resolve", approval_id=self.agent("status")["approval"]["approval_id"], decision="rejected")
        self.assertEqual(self.agent("status")["approval"]["status"], "rejected")
        self.assertEqual(self.human("status")["state"], "paused")
        self.human("resume")
    def test_live_pointer_only_human_and_releases_on_finish(self):
        self.authorize()
        self.assertNotIn("viewer", self.agent("status"))
        self.assertEqual(self.human("status")["viewer"]["framebuffer"], "/test/Xvfb_screen0")
        with self.assertRaises(ControlError): self.human("button_down", x=1,y=2)
        with self.assertRaises(ControlError): self.agent("button_down", x=1,y=2)
        self.human("takeover")
        self.human("button_down", x=20,y=30)
        self.human("move", x=50,y=60)
        self.human("finish_takeover")
        self.assertEqual(self.desktop.actions[-1], ("up", (50,60,"left")))
        self.assertIsNone(self.c.manual_button)

    def test_cursor_events_only_for_local_viewer(self):
        self.authorize()
        self.agent("move", x=10, y=20)
        self.agent("click", x=30, y=40)
        self.agent("drag", x1=30, y1=40, x2=125, y2=180)
        frame = self.human("screenshot")
        self.assertEqual([e["kind"] for e in frame["cursor_events"]], ["move", "click", "drag"])
        self.assertEqual(frame["cursor_events"][-1]["start"], [30, 40])
        self.assertEqual(frame["cursor_events"][-1]["end"], [125, 180])
        self.assertNotIn("cursor_events", self.agent("screenshot"))
        self.human("takeover")
        self.human("click", x=100, y=100)
        self.assertEqual(len(self.human("screenshot")["cursor_events"]), 3)

    def test_smart_screenshot(self):
        self.authorize()
        first = self.agent("screenshot")
        repeated = self.agent("screenshot", if_changed_since=first["sha256"])
        self.assertTrue(repeated["unchanged"])
        self.assertNotIn("data", repeated)
        self.human("pause")
        with self.assertRaises(ControlError): self.agent("screenshot", if_changed_since=first["sha256"])
    def test_view_toggle_and_input_bounds(self):
        self.authorize()
        self.assertEqual(self.human("viewer_toggle")["viewer_toggle_count"], 1)
        with self.assertRaises(ControlError): self.agent("move", x=-1, y=2)
        with self.assertRaises(ControlError): self.agent("click", x=1280, y=0)
        with self.assertRaises(ControlError): self.agent("key", combo="--clearmodifiers")
        with self.assertRaises(ControlError): self.agent("launch", app="/bin/sh")
        with self.assertRaises(ControlError): self.human("move", x=1, y=1)
    def test_handoff_queue_is_explicit(self):
        self.authorize()
        task = self.agent("delegate", target="Rafal", task="Review this file")
        self.assertEqual(task["status"], "queued")
        self.assertEqual(self.agent("inbox", target="Rafal")[0]["task_id"], task["task_id"])
        self.human("task_resolve", task_id=task["task_id"], status="completed", result="Done")
        self.assertEqual(self.agent("task_status", task_id=task["task_id"])["result"], "Done")
        self.assertEqual(self.human("status")["task_queue_count"], 0)
    def test_mcp_with_real_controller_policy(self):
        self.authorize()
        server = MCPServer(lambda method, args: self.c.dispatch({"method": method, "params": args, "token": self.c.token}))
        server.handle({"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-11-25"}})
        server.handle({"jsonrpc":"2.0","method":"notifications/initialized"})
        def call(name, args):
            return server.handle({"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":name,"arguments":args}})["result"]
        self.assertEqual(call("get_screenshot", {})["content"][0]["type"], "image")
        self.human("pause")
        # Bridge catches IPCError; adapt this direct test's controller exception as IPC would.
        def dispatch(method,args):
            try: return self.c.dispatch({"method":method,"params":args,"token":self.c.token})
            except ControlError as e: raise IPCError(str(e)) from e
        server.dispatch = dispatch
        self.assertTrue(call("get_screenshot", {})["isError"])
    def test_crashed_backend_revokes(self):
        self.authorize(); self.desktop.running = False
        status = self.human("status")
        self.assertEqual(status["state"], "stopped")
        self.assertFalse(status["agent_enabled"])
        self.assertFalse(token_path(self.path).exists())
    def test_private_dir(self):
        self.assertEqual(ensure_private_dir(Path(self.tmp.name)), Path(self.tmp.name))
        insecure = Path(self.tmp.name) / "insecure"; insecure.mkdir(mode=0o755)
        with self.assertRaises(IPCError): ensure_private_dir(insecure)


if __name__ == "__main__": unittest.main()
