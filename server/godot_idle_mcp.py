#!/usr/bin/env python3
"""godot-idle-mcp: a minimal MCP server for debugging Godot idle games.

Zero third-party dependencies (Python 3.9+ standard library only).

The server speaks MCP over stdio (newline-delimited JSON-RPC) and forwards
tool calls to a small GDScript bridge running inside a *debug* build of the
game over a localhost-only TCP connection authenticated with a shared token.

Environment variables:
    GODOT_IDLE_MCP_TOKEN  Shared secret. Required; must match the token the
                          game bridge was started with.
    GODOT_IDLE_MCP_HOST   Bridge host. Default 127.0.0.1 (keep it local).
    GODOT_IDLE_MCP_PORT   Bridge port. Default 6510.

Original implementation; not affiliated with any commercial Godot MCP tool.
"""

from __future__ import annotations

import json
import os
import socket
import sys
from typing import Any, Callable, Optional

VERSION = "0.1.0"
DEFAULT_PROTOCOL_VERSION = "2024-11-05"
SUPPORTED_PROTOCOL_VERSIONS = {"2024-11-05", "2025-03-26", "2025-06-18"}

MAX_RESPONSE_BYTES = 16 * 1024 * 1024  # screenshots are the big payloads
MAX_COORD = 10000
MAX_SWIPE_MS = 5000
MAX_OFFLINE_SECONDS = 7 * 24 * 3600  # one week
MIN_TIME_SCALE = 0.05
MAX_TIME_SCALE = 20.0

ALLOWED_KEYS = {
    "enter", "escape", "space", "tab", "backspace", "delete",
    "up", "down", "left", "right", "home", "end",
    "pageup", "pagedown",
}


class ToolError(Exception):
    """An error that should be returned to the agent as a tool result."""


# --------------------------------------------------------------------------
# Bridge client
# --------------------------------------------------------------------------

class BridgeClient:
    """One short-lived TCP connection per tool call. Simple and robust."""

    def __init__(self, host: str, port: int, token: str, timeout: float = 10.0):
        self.host = host
        self.port = port
        self.token = token
        self.timeout = timeout

    @classmethod
    def from_env(cls) -> "BridgeClient":
        return cls(
            host=os.environ.get("GODOT_IDLE_MCP_HOST", "127.0.0.1"),
            port=int(os.environ.get("GODOT_IDLE_MCP_PORT", "6510")),
            token=os.environ.get("GODOT_IDLE_MCP_TOKEN", ""),
        )

    def call(self, method: str, params: dict[str, Any]) -> Any:
        if not self.token:
            raise ToolError(
                "GODOT_IDLE_MCP_TOKEN is not set for the MCP server. "
                "Set the same token in the MCP client config (env) and in the "
                "game's environment / project settings, then restart both."
            )
        request = json.dumps(
            {"token": self.token, "method": method, "params": params}
        ).encode("utf-8") + b"\n"
        try:
            with socket.create_connection((self.host, self.port), timeout=self.timeout) as sock:
                sock.settimeout(self.timeout)
                sock.sendall(request)
                buf = bytearray()
                while b"\n" not in buf:
                    chunk = sock.recv(65536)
                    if not chunk:
                        break
                    buf.extend(chunk)
                    if len(buf) > MAX_RESPONSE_BYTES:
                        raise ToolError("Bridge response exceeded the 16 MiB safety limit.")
        except ConnectionRefusedError:
            raise ToolError(
                f"Could not connect to the Godot bridge at {self.host}:{self.port}. "
                "Is the game running in a debug build with the godot_idle_mcp "
                "autoload enabled and GODOT_IDLE_MCP_TOKEN set?"
            ) from None
        except socket.timeout:
            raise ToolError(
                f"Timed out waiting for the Godot bridge at {self.host}:{self.port}. "
                "The game may be paused, frozen, or busy; check the Godot window."
            ) from None
        except OSError as exc:
            raise ToolError(f"Bridge connection failed: {exc}") from None

        line = bytes(buf).split(b"\n", 1)[0]
        if not line:
            raise ToolError("Bridge closed the connection without responding.")
        try:
            response = json.loads(line.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise ToolError("Bridge returned a non-JSON response.") from None
        if not response.get("ok", False):
            raise ToolError(str(response.get("error", "Unknown bridge error.")))
        return response.get("result")


# --------------------------------------------------------------------------
# Parameter validation (server-side, before anything reaches the game)
# --------------------------------------------------------------------------

def _num(params: dict, name: str, lo: float, hi: float) -> float:
    value = params.get(name)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ToolError(f"Parameter '{name}' must be a number between {lo} and {hi}.")
    if not (lo <= float(value) <= hi):
        raise ToolError(f"Parameter '{name}'={value} is out of range [{lo}, {hi}].")
    return float(value)


def _int(params: dict, name: str, lo: int, hi: int, default: Optional[int] = None) -> int:
    value = params.get(name, default)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ToolError(f"Parameter '{name}' must be an integer between {lo} and {hi}.")
    if not (lo <= value <= hi):
        raise ToolError(f"Parameter '{name}'={value} is out of range [{lo}, {hi}].")
    return value


def validate(tool: str, params: dict[str, Any]) -> dict[str, Any]:
    """Return a cleaned parameter dict, or raise ToolError."""
    if not isinstance(params, dict):
        raise ToolError("Tool arguments must be a JSON object.")
    p: dict[str, Any] = {}
    if tool in ("ping", "game_info", "screenshot", "idle_state"):
        return p
    if tool == "tap":
        p["x"] = _num(params, "x", 0, MAX_COORD)
        p["y"] = _num(params, "y", 0, MAX_COORD)
    elif tool == "swipe":
        p["x1"] = _num(params, "x1", 0, MAX_COORD)
        p["y1"] = _num(params, "y1", 0, MAX_COORD)
        p["x2"] = _num(params, "x2", 0, MAX_COORD)
        p["y2"] = _num(params, "y2", 0, MAX_COORD)
        p["duration_ms"] = _int(params, "duration_ms", 0, MAX_SWIPE_MS, default=300)
    elif tool == "key":
        name = params.get("name")
        if not isinstance(name, str) or not name:
            raise ToolError("Parameter 'name' must be a key name string, e.g. 'enter' or 'a'.")
        lowered = name.lower()
        if lowered not in ALLOWED_KEYS and not (len(lowered) == 1 and lowered.isalnum()):
            raise ToolError(
                f"Key '{name}' is not allowed. Allowed: {sorted(ALLOWED_KEYS)} "
                "or a single letter/digit."
            )
        p["name"] = lowered
    elif tool == "scene_tree":
        p["max_depth"] = _int(params, "max_depth", 1, 12, default=6)
        p["max_nodes"] = _int(params, "max_nodes", 1, 2000, default=300)
    elif tool == "node_state":
        path = params.get("path")
        if not isinstance(path, str) or not path or len(path) > 512:
            raise ToolError("Parameter 'path' must be a node path string (max 512 chars).")
        props = params.get("properties", [])
        if not isinstance(props, list) or len(props) > 32 or not all(
            isinstance(x, str) and x and len(x) <= 128 for x in props
        ):
            raise ToolError("Parameter 'properties' must be a list of up to 32 property names.")
        p["path"] = path
        p["properties"] = props
    elif tool == "set_time_scale":
        p["scale"] = _num(params, "scale", MIN_TIME_SCALE, MAX_TIME_SCALE)
    elif tool == "advance_offline":
        p["seconds"] = _num(params, "seconds", 0, MAX_OFFLINE_SECONDS)
    elif tool == "recent_logs":
        p["limit"] = _int(params, "limit", 1, 200, default=50)
    else:
        raise ToolError(f"Unknown tool '{tool}'. Call tools/list to see available tools.")
    return p


# --------------------------------------------------------------------------
# Tool definitions
# --------------------------------------------------------------------------

def _schema(properties: dict, required: Optional[list] = None) -> dict:
    schema: dict[str, Any] = {"type": "object", "properties": properties}
    if required:
        schema["required"] = required
    return schema


_NUM = {"type": "number"}
TOOLS: list[dict[str, Any]] = [
    {
        "name": "ping",
        "description": "Check the bridge is alive. Returns pong and bridge version.",
        "inputSchema": _schema({}),
    },
    {
        "name": "game_info",
        "description": "Godot version, current scene, viewport size, FPS, OS, debug flag.",
        "inputSchema": _schema({}),
    },
    {
        "name": "screenshot",
        "description": "Capture the game viewport as a PNG image. Coordinates for tap/swipe are in viewport pixels; use game_info for the size.",
        "inputSchema": _schema({}),
    },
    {
        "name": "tap",
        "description": "Tap at viewport coordinates (x, y). Sends touch + mouse button events.",
        "inputSchema": _schema({"x": _NUM, "y": _NUM}, ["x", "y"]),
    },
    {
        "name": "swipe",
        "description": "Swipe/drag from (x1, y1) to (x2, y2) over duration_ms (default 300).",
        "inputSchema": _schema(
            {"x1": _NUM, "y1": _NUM, "x2": _NUM, "y2": _NUM,
             "duration_ms": {"type": "integer"}}, ["x1", "y1", "x2", "y2"]),
    },
    {
        "name": "key",
        "description": "Press a key: enter/escape/space/tab/backspace/delete/arrows/home/end/pageup/pagedown or one letter/digit.",
        "inputSchema": _schema({"name": {"type": "string"}}, ["name"]),
    },
    {
        "name": "scene_tree",
        "description": "Snapshot of the scene tree (name, type, path) with depth and node-count caps.",
        "inputSchema": _schema(
            {"max_depth": {"type": "integer"}, "max_nodes": {"type": "integer"}}),
    },
    {
        "name": "node_state",
        "description": "Read named properties of one node by path (read-only, type-safe serialization). Empty properties returns basic info only.",
        "inputSchema": _schema(
            {"path": {"type": "string"},
             "properties": {"type": "array", "items": {"type": "string"}}}, ["path"]),
    },
    {
        "name": "set_time_scale",
        "description": f"Set Engine.time_scale ({MIN_TIME_SCALE}..{MAX_TIME_SCALE}). Useful to fast-forward idle ticks. Note: timers using real time are unaffected.",
        "inputSchema": _schema({"scale": _NUM}, ["scale"]),
    },
    {
        "name": "idle_state",
        "description": "Call mcp_get_state() on the first node in group 'mcp_debug' and return its Dictionary (currencies, rates, save version...). Errors clearly if the game has not implemented it.",
        "inputSchema": _schema({}),
    },
    {
        "name": "advance_offline",
        "description": "Call mcp_advance_offline(seconds) on the 'mcp_debug' node to simulate offline earnings without waiting. Max 7 days per call.",
        "inputSchema": _schema({"seconds": _NUM}, ["seconds"]),
    },
    {
        "name": "recent_logs",
        "description": "Recent bridge event log entries (connections, tool calls, errors). Engine errors are not captured; see README limitations.",
        "inputSchema": _schema({"limit": {"type": "integer"}}),
    },
]
TOOL_NAMES = {t["name"] for t in TOOLS}


# --------------------------------------------------------------------------
# MCP dispatch
# --------------------------------------------------------------------------

def _result(msg_id: Any, result: Any) -> dict:
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def _error(msg_id: Any, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": msg_id,
            "error": {"code": code, "message": message}}


def _tool_text(text: str, is_error: bool = False) -> dict:
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


def call_tool(name: str, arguments: dict, bridge: BridgeClient) -> dict:
    if name not in TOOL_NAMES:
        return _tool_text(
            f"Unknown tool '{name}'. Available: {sorted(TOOL_NAMES)}", is_error=True)
    try:
        params = validate(name, arguments or {})
        result = bridge.call(name, params)
    except ToolError as exc:
        return _tool_text(str(exc), is_error=True)
    if name == "screenshot" and isinstance(result, dict) and result.get("png_base64"):
        return {
            "content": [
                {"type": "image", "data": result["png_base64"], "mimeType": "image/png"},
                {"type": "text",
                 "text": f"Screenshot {result.get('width')}x{result.get('height')} (viewport pixels)."},
            ],
            "isError": False,
        }
    return _tool_text(json.dumps(result, ensure_ascii=False, indent=2))


def handle_message(msg: Any, bridge_factory: Callable[[], BridgeClient]) -> Optional[dict]:
    """Handle one JSON-RPC message. Returns None for notifications."""
    if not isinstance(msg, dict):
        return _error(None, -32600, "Invalid Request: expected a JSON object.")
    method = msg.get("method")
    msg_id = msg.get("id")
    if msg_id is None:
        return None  # notification: never respond
    params = msg.get("params") or {}
    if method == "initialize":
        requested = params.get("protocolVersion")
        version = requested if requested in SUPPORTED_PROTOCOL_VERSIONS \
            else DEFAULT_PROTOCOL_VERSION
        return _result(msg_id, {
            "protocolVersion": version,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "godot-idle-mcp", "version": VERSION},
        })
    if method == "ping":
        return _result(msg_id, {})
    if method == "tools/list":
        return _result(msg_id, {"tools": TOOLS})
    if method == "tools/call":
        name = params.get("name", "")
        arguments = params.get("arguments") or {}
        return _result(msg_id, call_tool(name, arguments, bridge_factory()))
    return _error(msg_id, -32601, f"Method not found: {method}")


def main() -> int:
    bridge_factory = BridgeClient.from_env
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            response: Optional[dict] = _error(None, -32700, "Parse error: invalid JSON.")
        else:
            response = handle_message(msg, bridge_factory)
        if response is not None:
            sys.stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
