"""Local human-facing control for ComputerUser's daemon.

This command is not an MCP tool. It uses the owner's local Unix socket to
manage a session and may pause or revoke AI access.
"""
from __future__ import annotations

import argparse
import base64
import binascii
import json
from pathlib import Path
import sys
from typing import Any, Sequence

from . import ipc


def _command(subparsers: Any, name: str, method: str, help_text: str, **kwargs: Any) -> argparse.ArgumentParser:
    parser = subparsers.add_parser(name, help=help_text, description=help_text, **kwargs)
    parser.set_defaults(method=f"human.{method}")
    return parser


def _optionally_reason(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--reason", help="Explain why human control is needed (optional).")


def _coordinates(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("x", type=int)
    parser.add_argument("y", type=int)


def _button(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--button", choices=("left", "middle", "right"), default="left")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="computeruser",
        description="Manage your local ComputerUser AI desktop. Commands require the running daemon.",
    )
    parser.add_argument("--socket", type=Path, help="Use an alternate daemon Unix socket.")
    sub = parser.add_subparsers(dest="command")
    parser.set_defaults(method="human.status")
    _command(sub, "status", "status", "Read desktop and agent status.")
    _command(sub, "activity", "activity", "Show recent activity metadata (no screenshots or typed text).")
    _command(sub, "viewer-toggle", "viewer_toggle", "Toggle the viewer in the running tray.")
    _command(sub, "waybar", "status", "Print compact status JSON for a Waybar custom module.")
    _command(sub, "doctor", "status", "Check local environment and installed backend dependencies.")
    launch = _command(sub, "launch", "launch", "Launch an allowed program during human takeover.")
    launch.add_argument("app", choices=("browser", "firefox", "chromium", "editor", "calculator", "files"))
    start = _command(sub, "start", "start", "Start a separate AI desktop.")
    start.add_argument("--backend", choices=("auto", "x11", "wayland"), default="auto")
    start.add_argument("--width", type=int, default=1280)
    start.add_argument("--height", type=int, default=800)
    _command(sub, "stop", "stop", "Stop the virtual desktop and revoke its agent token.")
    _command(sub, "enable", "enable_agent", "Authorize MCP access for the current session.", aliases=["enable-agent"])
    _command(sub, "revoke", "revoke", "Immediately revoke the agent's access.", aliases=["emergency-stop"])
    _command(sub, "pause", "pause", "Pause the agent and block its screenshots and inputs.")
    _command(sub, "resume", "resume", "Resume a paused agent.")
    takeover = _command(sub, "takeover", "takeover", "Enter private human control; agent access pauses.")
    _optionally_reason(takeover)
    _command(sub, "finish-takeover", "finish_takeover", "Return control after a private takeover.")
    screenshot = _command(sub, "screenshot", "screenshot", "Save a screenshot locally (never sent to the agent).")
    screenshot.add_argument("output", nargs="?", default="-", help="Output PNG path or '-' for stdout.")
    move = _command(sub, "move", "move", "Move the virtual cursor during human takeover.")
    _coordinates(move)
    click = _command(sub, "click", "click", "Click the virtual desktop during human takeover.")
    _coordinates(click)
    _button(click)
    drag = _command(sub, "drag", "drag", "Drag on the virtual desktop during human takeover.")
    for coordinate in ("x1", "y1", "x2", "y2"):
        drag.add_argument(coordinate, type=int)
    _button(drag)
    scroll = _command(sub, "scroll", "scroll", "Scroll the virtual desktop during human takeover.")
    scroll.add_argument("dx", type=int)
    scroll.add_argument("dy", type=int)
    type_text = _command(sub, "type", "type", "Type text during human takeover. Avoid exposing secrets to shell history.")
    source = type_text.add_mutually_exclusive_group(required=True)
    source.add_argument("--text", help="Text to type (not recommended for sensitive input).")
    source.add_argument("--stdin", action="store_true", help="Read text from standard input rather than command arguments.")
    key = _command(sub, "key", "key", "Press a shortcut during human takeover.")
    key.add_argument("combo")
    approval = _command(sub, "resolve-approval", "approval_resolve", "Approve or reject an agent-requested sensitive operation.")
    approval.add_argument("approval_id")
    approval.add_argument("decision", choices=("approved", "rejected"))
    _command(sub, "tasks", "task_list", "List queued agent handoffs.", aliases=["task-list"])
    resolve = _command(sub, "resolve-task", "task_resolve", "Mark a queued handoff as completed or rejected.")
    resolve.add_argument("task_id")
    resolve.add_argument("status", choices=("completed", "rejected"))
    resolve.add_argument("--result", help="Optional result or rejection reason.")
    return parser


def _save_screenshot(result: Any, output: str) -> None:
    if not isinstance(result, dict) or result.get("mime_type") != "image/png" or not isinstance(result.get("data"), str):
        raise ValueError("Invalid screenshot from daemon")
    try:
        data = base64.b64decode(result["data"], validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ValueError("Invalid PNG encoding from daemon") from exc
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("Screenshot from daemon is not a PNG image")
    if output == "-":
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()
    else:
        # Private permissions by default; refuse accidental overwrite.
        import os
        fd = os.open(output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        print(str(Path(output)))


def main(argv: Sequence[str] | None = None) -> int:
    args = vars(build_parser().parse_args(argv))
    socket_path = args.pop("socket")
    command = args.pop("command")
    method = args.pop("method")
    output = args.pop("output", None)
    from_stdin = args.pop("stdin", False)
    params = {key: value for key, value in args.items() if value is not None}
    try:
        if command == "type" and from_stdin:
            params["text"] = sys.stdin.read(4097)
            if len(params["text"]) > 4096:
                raise ValueError("Text exceeds the supported 4096-character limit")
        if command == "doctor":
            from .platforms import host_info
            print(json.dumps(host_info(), indent=2, ensure_ascii=False))
            return 0
        if command == "waybar":
            try:
                result = ipc.request(method, params, socket_path=socket_path, timeout=1)
                state = result.get("state", "offline")
                print(json.dumps({"text": "AI: " + state, "class": state, "tooltip": "ComputerUser — " + state}))
            except ipc.IPCError:
                print(json.dumps({"text": "AI: offline", "class": "offline", "tooltip": "ComputerUser daemon is not running"}))
            return 0
        if command == "viewer-toggle" and socket_path is None:
            from .tray_shortcut import send_toggle
            if send_toggle():
                print(json.dumps({"delivered": True, "via": "tray"}))
                return 0
        result = ipc.request(method, params, socket_path=socket_path)
        if method == "human.screenshot":
            _save_screenshot(result, output)
        else:
            print(json.dumps(result, indent=2, ensure_ascii=False))
    except (ipc.IPCError, OSError, ValueError) as exc:
        print(f"ComputerUser: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
