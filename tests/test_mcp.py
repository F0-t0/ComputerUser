"""Pure stdlib tests for MCP framing, tool policy, and CLI dispatch."""
import base64
import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from computeruser import cli, mcp, ipc


def request(method, params=None, request_id=1):
    obj = {"jsonrpc": "2.0", "id": request_id, "method": method}
    if params is not None:
        obj["params"] = params
    return obj


class MCPTests(unittest.TestCase):
    def setUp(self):
        self.dispatch = mock.Mock(return_value={"state": "active"})
        self.server = mcp.MCPServer(self.dispatch)
        self.server.handle(request("initialize", {"protocolVersion": "2025-03-26"}))
        self.server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def call(self, name, arguments=None):
        return self.server.handle(request("tools/call", {"name": name, "arguments": arguments or {}}))

    def test_handshake(self):
        server = mcp.MCPServer(self.dispatch)
        not_ready = server.handle(request("tools/list"))
        self.assertIn("error", not_ready)
        answer = server.handle(request("initialize", {"protocolVersion": "2025-03-26"}))
        self.assertEqual(answer["result"]["protocolVersion"], "2025-03-26")
        self.assertIn("tools", answer["result"]["capabilities"])
        self.assertIsNone(server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}))
        self.assertIn("result", server.handle(request("tools/list")))

    def test_no_human_tools(self):
        tools = self.server.handle(request("tools/list"))["result"]["tools"]
        names = {t["name"] for t in tools}
        self.assertIn("get_screenshot", names)
        self.assertIn("request_user_takeover", names)
        self.assertTrue(all(tool.method.startswith("agent.") for tool in mcp.TOOLS.values()))
        self.assertNotIn("resume", names)
        self.assertNotIn("enable_agent", names)
        self.assertNotIn("stop", names)
        self.assertNotIn("start", names)
        self.assertIn("error", self.call("human.start"))
        self.dispatch.assert_not_called()

    def test_coordinate_validation_and_defaults(self):
        good = self.call("mouse_click", {"x": 1, "y": 7})
        self.assertFalse(good["result"]["isError"])
        self.dispatch.assert_called_once_with("agent.click", {"x": 1, "y": 7, "button": "left"})
        for args in ({"x": -1, "y": 0}, {"x": True, "y": 1}, {"x": 1, "y": 1, "button": "unknown"}, {"x": 1, "y": 1, "extra": 1}):
            with self.subTest(args=args):
                self.assertTrue(self.call("mouse_click", args)["result"]["isError"])
        self.assertEqual(self.dispatch.call_count, 1)

    def test_launch_allowlist(self):
        self.assertFalse(self.call("open_application", {"app": "browser"})["result"]["isError"])
        self.assertTrue(self.call("open_application", {"app": "/bin/bash"})["result"]["isError"])
        self.assertTrue(self.call("open_application", {"app": "browser", "args": ["--foo"]})["result"]["isError"])
        self.dispatch.assert_called_once_with("agent.launch", {"app": "browser"})

    def test_png_is_mcp_image(self):
        png_header = b"\x89PNG\r\n\x1a\n"
        data = base64.b64encode(png_header).decode()
        self.dispatch.return_value = {"mime_type": "image/png", "data": data, "width": 10, "height": 20}
        content = self.call("get_screenshot")["result"]["content"]
        self.assertEqual(content[0], {"type": "image", "data": data, "mimeType": "image/png"})
        self.assertIn("10 × 20", content[1]["text"])
        self.dispatch.assert_called_once_with("agent.screenshot", {})

    def test_daemon_error_is_tool_error(self):
        self.dispatch.side_effect = ipc.IPCError("Agent is paused")
        result = self.call("get_screenshot")["result"]
        self.assertTrue(result["isError"])
        self.assertIn("paused", result["content"][0]["text"])
        self.assertNotIn("image", str(result))

    def test_stdio_json_lines(self):
        inputs = [request("ping", request_id=0), {"jsonrpc": "2.0", "method": "notifications/initialized"}, request("tools/list", request_id="three")]
        source = io.StringIO("not json\n" + "\n".join(json.dumps(obj) for obj in inputs) + "\n")
        target = io.StringIO()
        mcp.serve(self.server, source, target)
        replies = [json.loads(line) for line in target.getvalue().splitlines()]
        self.assertEqual(len(replies), 3)
        self.assertEqual(replies[0]["error"]["code"], -32700)
        self.assertEqual(replies[1]["id"], 0)
        self.assertEqual(replies[2]["id"], "three")


class CLITests(unittest.TestCase):
    def test_start_dispatch(self):
        with mock.patch.object(ipc, "request", return_value={"running": True}) as fake, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["start", "--backend", "x11", "--width", "800", "--height", "600"]), 0)
            fake.assert_called_once_with("human.start", {"backend": "x11", "width": 800, "height": 600}, socket_path=None)

    def test_default_is_status(self):
        with mock.patch.object(ipc, "request", return_value={"running": False}) as fake, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main([]), 0)
            fake.assert_called_once_with("human.status", {}, socket_path=None)

    def test_screenshot_is_private_and_no_overwrite(self):
        png = b"\x89PNG\r\n\x1a\n"
        result = {"mime_type": "image/png", "data": base64.b64encode(png).decode()}
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "photo.png"
            with mock.patch.object(ipc, "request", return_value=result) as fake, contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(cli.main(["screenshot", str(output)]), 0)
                self.assertEqual(output.read_bytes(), png)
                self.assertEqual(output.stat().st_mode & 0o777, 0o600)
                self.assertEqual(cli.main(["screenshot", str(output)]), 1)
                fake.assert_called_with("human.screenshot", {}, socket_path=None)


if __name__ == "__main__":
    unittest.main()
