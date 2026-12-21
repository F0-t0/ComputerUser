"""ComputerUser's local Model Context Protocol bridge (JSON-RPC over stdio).

The bridge intentionally exposes only agent operations. The daemon owns the
actual policy and authenticates every agent operation independently.
"""
from __future__ import annotations

import base64
import binascii
import json
import os
import sys
from dataclasses import dataclass
from typing import Any, Callable, TextIO

from . import ipc, __version__

SERVER_INFO = {"name": "computeruser", "version": __version__}
PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
MAX_MESSAGE_SIZE = 1024 * 1024
SERVER_INSTRUCTIONS = (
    "ComputerUser controls an explicitly authorized, separate virtual desktop. "
    "Use get_status to inspect the state, and get_screenshot before clicking. "
    "If human intervention is needed, request takeover and stop issuing input "
    "until the user resumes the session. Request approval before sensitive actions such as purchases, publishing, or deleting data, and respect rejections. Do not request, store, or type the "
    "user's passwords or MFA codes."
)


def _object(properties: dict[str, Any] | None = None, required: tuple[str, ...] = ()) -> dict[str, Any]:
    schema: dict[str, Any] = {
        "type": "object", "properties": properties or {}, "additionalProperties": False,
    }
    if required:
        schema["required"] = list(required)
    return schema


def _integer(description: str, minimum: int, maximum: int) -> dict[str, Any]:
    return {"type": "integer", "minimum": minimum, "maximum": maximum, "description": description}


def _string(description: str, maximum: int = 1024, minimum: int = 0) -> dict[str, Any]:
    return {"type": "string", "description": description, "minLength": minimum, "maxLength": maximum}


@dataclass(frozen=True)
class Tool:
    name: str
    method: str
    description: str
    schema: dict[str, Any]
    read_only: bool = False
    image: bool = False

    def describe(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "inputSchema": self.schema,
            "annotations": {
                "readOnlyHint": self.read_only,
                # Desktop interactions may have real side effects, and are not
                # idempotent. Tool hints do not enforce permissions.
                "destructiveHint": not self.read_only,
                "idempotentHint": self.read_only,
                "openWorldHint": True,
            },
        }


# Agent operations only, regardless of what other methods the daemon supports.
_COORDS = {"x": _integer("Horizontal pixel coordinate", 0, 16383),
           "y": _integer("Vertical pixel coordinate", 0, 16383)}
TOOLS = {tool.name: tool for tool in (
    Tool("get_status", "agent.status", "Get current AI desktop session and control status.", _object(), True),
    Tool("get_screenshot", "agent.screenshot", "Capture the authorized virtual desktop as a PNG image; pass the prior sha256 as if_changed_since to avoid retransmitting an identical PNG; unavailable during a private user takeover.", _object({"if_changed_since": _string("Previous SHA-256 digest (lowercase hexadecimal)", 64, 64)}), True, True),
    Tool("mouse_move", "agent.move", "Move the virtual desktop cursor.", _object(_COORDS, ("x", "y"))),
    Tool("mouse_click", "agent.click", "Click at a position on the virtual desktop.", _object({**_COORDS, "button": {"type": "string", "enum": ["left", "middle", "right"], "default": "left"}}, ("x", "y"))),
    Tool("mouse_drag", "agent.drag", "Drag from one coordinate to another on the virtual desktop.", _object({**{f"{axis}{i}": schema for i in (1, 2) for axis, schema in _COORDS.items()}, "button": {"type": "string", "enum": ["left", "middle", "right"], "default": "left"}}, ("x1", "y1", "x2", "y2"))),
    Tool("mouse_scroll", "agent.scroll", "Scroll the virtual desktop by signed wheel steps (right/down positive).", _object({"dx": _integer("Horizontal steps", -50, 50), "dy": _integer("Vertical steps", -50, 50)}, ("dx", "dy"))),
    Tool("keyboard_type", "agent.type", "Type text into the virtual desktop's focused window. Never type secrets.", _object({"text": _string("Text", 4096)}, ("text",))),
    Tool("keyboard_shortcut", "agent.key", "Press a shortcut using X11 key names, for example CTRL+L or Return.", _object({"combo": _string("Key combination", 100, 1)}, ("combo",))),
    Tool("open_application", "agent.launch", "Start an allowed application in the virtual desktop. Arbitrary executable paths or arguments are not supported.", _object({"app": {"type": "string", "enum": ["browser", "firefox", "chromium", "editor", "calculator", "files"]}}, ("app",))),
    Tool("request_user_takeover", "agent.request_takeover", "Ask the user to take over the session privately. Agent input and screenshots are paused while they help.", _object({"reason": _string("What the user needs to do; no credentials", 500, 1)}, ("reason",))),
    Tool("request_approval", "agent.request_approval", "Request explicit user approval before a sensitive action; pauses the agent until review and resume. Do not execute rejected actions.", _object({"action": _string("Describe the proposed action and its consequences; no secrets", 1000, 1)}, ("action",))),
    Tool("delegate_task", "agent.delegate", "Queue a task for another agent. This records a handoff, but does not run the target agent automatically.", _object({"target": _string("Target agent or service", 100, 1), "task": _string("Task description; do not include passwords or other secrets", 4000, 1)}, ("target", "task"))),
    Tool("list_delegated_tasks", "agent.inbox", "Inspect explicitly queued handoffs. This does not start or complete tasks.", _object({"target": _string("Optional agent or service filter", 100, 1)}), True),
    Tool("task_status", "agent.task_status", "Read the current status of a previously queued handoff.", _object({"task_id": _string("Task ID", 80, 1)}, ("task_id",)), True),
)}


def _validate(value: Any, schema: dict[str, Any], location: str = "arguments") -> Any:
    """Strictly validate the subset of JSON Schema used by our tool definitions."""
    kind = schema["type"]
    if kind == "object":
        if not isinstance(value, dict):
            raise ValueError(f"{location} must be an object")
        properties = schema["properties"]
        for field in value:
            if field not in properties:
                raise ValueError(f"Unknown parameter: {field}")
        for field in schema.get("required", []):
            if field not in value:
                raise ValueError(f"Missing parameter: {field}")
        validated = {}
        for field, validator in properties.items():
            if field in value:
                validated[field] = _validate(value[field], validator, f"{location}.{field}")
            elif "default" in validator:
                validated[field] = validator["default"]
        return validated
    if kind == "array":
        if not isinstance(value, list) or len(value) > schema["maxItems"]:
            raise ValueError(f"{location} must be an array of at most {schema['maxItems']} items")
        return [_validate(item, schema["items"], f"{location}[{i}]") for i, item in enumerate(value)]
    if kind == "integer":
        if type(value) is not int or not schema["minimum"] <= value <= schema["maximum"]:
            raise ValueError(f"{location} must be an integer between {schema['minimum']} and {schema['maximum']}")
    elif kind == "string":
        if not isinstance(value, str):
            raise ValueError(f"{location} must be a string")
        if len(value) < schema.get("minLength", 0) or len(value) > schema.get("maxLength", 1024):
            raise ValueError(f"{location} has an invalid length")
        if "\x00" in value:
            raise ValueError(f"{location} contains a NUL character")
    elif kind == "boolean":
        if type(value) is not bool:
            raise ValueError(f"{location} must be a boolean")
    else:
        raise ValueError(f"Unsupported schema type: {kind}")
    if "enum" in schema and value not in schema["enum"]:
        raise ValueError(f"{location} must be one of {schema['enum']}")
    return value


def _rpc_result(request_id: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def _rpc_error(request_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


def _tool_error(message: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": message}], "isError": True}


def _tool_result(tool: Tool, result: Any) -> dict[str, Any]:
    if tool.image:
        if isinstance(result, dict) and result.get("unchanged") is True:
            return {"content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}], "isError": False}
        # Daemon's IPC response is JSON; the raw PNG is therefore base64 encoded.
        data = result.get("data", result.get("png", result.get("image"))) if isinstance(result, dict) else result
        if not isinstance(data, str):
            raise ValueError("Invalid screenshot data from daemon")
        try:
            raw = base64.b64decode(data, validate=True)
        except (ValueError, binascii.Error) as exc:
            raise ValueError("Invalid screenshot encoding from daemon") from exc
        if not raw.startswith(b"\x89PNG\r\n\x1a\n"):
            raise ValueError("Daemon screenshot is not a PNG image")
        content: list[dict[str, Any]] = [{"type": "image", "data": data, "mimeType": "image/png"}]
        if isinstance(result, dict) and "width" in result and "height" in result:
            content.append({"type": "text", "text": f"Screenshot size: {result['width']} × {result['height']} pixels. SHA-256: {result.get('sha256', 'unavailable')}. Cursor: {result.get('cursor')}."})
    else:
        content = [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}]
    return {"content": content, "isError": False}


class MCPServer:
    def __init__(self, dispatch: Callable[[str, dict[str, Any]], Any]):
        self.dispatch = dispatch
        self.initialized = False
        self.negotiated_version: str | None = None

    def handle(self, request: Any) -> dict[str, Any] | None:
        if not isinstance(request, dict) or request.get("jsonrpc") != "2.0" or not isinstance(request.get("method"), str):
            return _rpc_error(None, -32600, "Invalid Request")
        request_id = request.get("id")
        if "id" in request and (type(request_id) not in (int, str)):
            return _rpc_error(None, -32600, "Invalid Request id")
        method = request["method"]
        params = request.get("params", {})
        if "id" not in request:
            if method == "notifications/initialized" and self.negotiated_version:
                self.initialized = True
            return None
        if not isinstance(params, dict):
            return _rpc_error(request_id, -32602, "Invalid params")
        if method == "initialize":
            if not isinstance(params.get("protocolVersion"), str):
                return _rpc_error(request_id, -32602, "protocolVersion is required")
            version = params["protocolVersion"]
            self.negotiated_version = version if version in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0]
            return _rpc_result(request_id, {
                "protocolVersion": self.negotiated_version,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": SERVER_INFO,
                "instructions": SERVER_INSTRUCTIONS,
            })
        if method == "ping":
            return _rpc_result(request_id, {})
        if not self.initialized:
            return _rpc_error(request_id, -32002, "Server is not initialized")
        if method == "tools/list":
            if params.get("cursor") is not None:
                return _rpc_error(request_id, -32602, "Invalid pagination cursor")
            return _rpc_result(request_id, {"tools": [tool.describe() for tool in TOOLS.values()]})
        if method == "tools/call":
            name = params.get("name")
            if not isinstance(name, str) or name not in TOOLS:
                return _rpc_error(request_id, -32602, "Unknown tool")
            tool = TOOLS[name]
            try:
                args = _validate(params.get("arguments", {}), tool.schema)
                result = self.dispatch(tool.method, args)
                return _rpc_result(request_id, _tool_result(tool, result))
            except Exception as exc:
                # A daemon rejection or argument error is visible as a tool
                # error, not protocol failure. No stacktrace on MCP stdout.
                return _rpc_result(request_id, _tool_error(str(exc)))
        return _rpc_error(request_id, -32601, "Method not found")


def serve(server: MCPServer, stdin: TextIO, stdout: TextIO) -> None:
    """Read and write newline-delimited JSON-RPC, never non-protocol output."""
    while True:
        line = stdin.readline(MAX_MESSAGE_SIZE + 1)
        if not line:
            break
        if len(line) > MAX_MESSAGE_SIZE:
            while line and not line.endswith("\n"):
                line = stdin.readline(MAX_MESSAGE_SIZE + 1)
            response = _rpc_error(None, -32600, "Message too large")
        else:
            try:
                response = server.handle(json.loads(line))
            except (json.JSONDecodeError, UnicodeError):
                response = _rpc_error(None, -32700, "Parse error")
        if response is not None:
            stdout.write(json.dumps(response, ensure_ascii=True, separators=(",", ":")) + "\n")
            stdout.flush()


def main() -> int:
    def dispatch(method: str, arguments: dict[str, Any]) -> Any:
        token = os.environ.get("COMPUTERUSER_TOKEN") or ipc.read_agent_token()
        return ipc.request(method, arguments, token=token)

    try:
        serve(MCPServer(dispatch), sys.stdin, sys.stdout)
    except (BrokenPipeError, KeyboardInterrupt):
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
