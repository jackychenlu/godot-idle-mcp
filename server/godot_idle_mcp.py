#!/usr/bin/env python3
"""godot-idle-mcp: an MCP server that lets an AI agent play-test a Godot game.

Zero third-party dependencies (Python 3.9+ standard library only).

The server speaks MCP over stdio (newline-delimited JSON-RPC) and forwards
tool calls to a small GDScript bridge running inside a *debug* build of the
game over a localhost-only TCP connection authenticated with a shared token.
It can also start and stop the game itself (launch_game), keep its console
output, save screenshots and compare them with baselines.

Environment variables:
    GODOT_IDLE_MCP_TOKEN      Shared secret for a game you start yourself. When
                              the server launches the game (launch_game) and
                              this is unset, it makes a random one.
    GODOT_IDLE_MCP_HOST       Bridge host. Default 127.0.0.1 (keep it local).
    GODOT_IDLE_MCP_PORT       Bridge port of the "default" instance. Default 6510.
    GODOT_IDLE_MCP_INSTANCES  Extra games you start yourself: "leader=6511,member=6512".
    GODOT_IDLE_MCP_ARTIFACTS  Folder for saved screenshots / diffs.
                              Default ./godot-mcp-artifacts
    GODOT_BIN                 Godot executable for launch_game. Default "godot".
    GODOT_PROJECT             Project folder (with project.godot) for launch_game.
    GODOT_IDLE_MCP_GODOT_ARGS Extra Godot arguments for launch_game, e.g.
                              "--rendering-driver opengl3".
    GODOT_IDLE_MCP_WRAPPER    Command put in front of Godot, e.g.
                              "xvfb-run -a -s '-screen 0 1280x800x24'" on a
                              machine without a display.

Without an MCP client, saved playthroughs can be replayed as tests:
    python3 godot_idle_mcp.py --play login.play.json shop.play.json

Original implementation; not affiliated with any commercial Godot MCP tool.
"""

from __future__ import annotations

import argparse
import atexit
import base64
import hmac
import hashlib
import collections
import json
import os
import re
import secrets
import shlex
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import zlib
from typing import Any, Callable, Optional

VERSION = "0.4.0"
DEFAULT_PROTOCOL_VERSION = "2024-11-05"
SUPPORTED_PROTOCOL_VERSIONS = {"2024-11-05", "2025-03-26", "2025-06-18"}

MAX_RESPONSE_BYTES = 32 * 1024 * 1024  # screenshots are the big payloads
MAX_COORD = 10000
MAX_SWIPE_MS = 5000
MAX_HOLD_MS = 10000
MAX_WAIT_MS = 120000
MAX_PERFORMANCE_MS = 60000
MAX_STEPS = 200
MAX_RUN_SECONDS = 600  # one run_steps call; --play has no limit
MAX_OFFLINE_SECONDS = 7 * 24 * 3600  # one week
MIN_TIME_SCALE = 0.05
MAX_TIME_SCALE = 20.0
MAX_TEXT = 2000
MAX_LAUNCH_ARGS = 32
OUTPUT_LINES = 5000

ALLOWED_KEYS = {
    "enter", "escape", "space", "tab", "backspace", "delete", "insert",
    "up", "down", "left", "right", "home", "end", "pageup", "pagedown",
    "shift", "ctrl", "alt", "meta",
} | {f"f{i}" for i in range(1, 13)}
MODIFIERS = {"shift", "ctrl", "alt", "meta"}
LOG_LEVELS = {"error", "warning", "script", "shader", "print", "stderr"}
WAIT_STATES = {"exists", "visible", "gone", "enabled"}

NAME_RE = re.compile(r"^[^\W_][\w.-]{0,99}$")  # letters (any script), digits, . _ -
INSTANCE_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
COMMAND_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")
PLAY_VAR_RE = re.compile(r"\$\{(PLAY_[A-Z0-9_]+)\}")
RESOLUTION_RE = re.compile(r"^\d{2,5}x\d{2,5}$")


class ToolError(Exception):
    """An error that should be returned to the agent as a tool result.

    code is one of ERROR_CODES (listed in the README) so an agent can branch on
    it without parsing the message; next optionally names the tool to try."""

    def __init__(self, message: str, code: str = "BAD_REQUEST", next_tool: Optional[dict] = None):
        super().__init__(message)
        self.code = code if code in ERROR_CODES else "BRIDGE_ERROR"
        self.next_tool = next_tool


ERROR_CODES = {
    # request / setup
    "BAD_REQUEST", "UNKNOWN_TOOL", "UNKNOWN_METHOD", "NOT_CONFIGURED", "INSTANCE_NOT_FOUND",
    "FILE_NOT_FOUND", "BAD_IMAGE",
    # connection to the game
    "CONNECTION_FAILED", "BRIDGE_TIMEOUT", "AUTH_FAILED", "BRIDGE_UNVERIFIED", "GAME_EXITED",
    # what the game found
    "NODE_NOT_FOUND", "ITEM_NOT_FOUND", "WRONG_TYPE", "NOT_VISIBLE", "DISABLED", "OUT_OF_VIEW",
    "NO_FOCUS", "UNKNOWN_INPUT", "TIMEOUT", "RENDER_FAILED", "NOT_IMPLEMENTED", "UNSUPPORTED", "GAME_ERROR",
    # a step of run_steps ran, but its result is a failure (image differs, too slow, engine errors)
    "STEP_FAILED",
    # an older bridge that sends no code
    "BRIDGE_ERROR",
}

# the tool that usually helps next, by error code
NEXT_TOOL = {
    "NODE_NOT_FOUND": {"tool": "find_nodes", "why": "see which nodes and texts exist right now"},
    "ITEM_NOT_FOUND": {"tool": "find_nodes", "why": "see the control and its entries"},
    "NO_FOCUS": {"tool": "find_nodes", "why": "pick the field by path or text_match"},
    "NOT_VISIBLE": {"tool": "wait_for", "why": "wait until it shows (state='visible')"},
    "DISABLED": {"tool": "wait_for", "why": "wait until it can be used (state='enabled')"},
    "OUT_OF_VIEW": {"tool": "screenshot", "why": "see where it is on screen"},
    "UNKNOWN_INPUT": {"tool": "game_info", "why": "it lists the project's Input Map actions"},
    "TIMEOUT": {"tool": "engine_log", "why": "check whether the game hit an error"},
    "CONNECTION_FAILED": {"tool": "launch_game", "why": "start the game with the bridge"},
    "BRIDGE_TIMEOUT": {"tool": "game_output", "why": "the game may be frozen; read its console output"},
    "GAME_EXITED": {"tool": "game_output", "why": "read the end of the game's console output"},
    "INSTANCE_NOT_FOUND": {"tool": "launch_game", "why": "start that instance"},
}

HELLO_PREFIX = "godot-idle-mcp/bridge:"
# (host, port, token) the server has seen prove the token with hello; cleared when a call fails
_VERIFIED: set = set()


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
        self.last_errors_total: Optional[int] = None

    @classmethod
    def from_env(cls) -> "BridgeClient":
        return cls(
            host=os.environ.get("GODOT_IDLE_MCP_HOST", "127.0.0.1"),
            port=int(os.environ.get("GODOT_IDLE_MCP_PORT", "6510")),
            token=os.environ.get("GODOT_IDLE_MCP_TOKEN", ""),
        )

    def call(self, method: str, params: dict[str, Any], timeout: Optional[float] = None) -> Any:
        if not self.token:
            raise ToolError(
                "GODOT_IDLE_MCP_TOKEN is not set for the MCP server. "
                "Set the same token in the MCP client config (env) and in the "
                "game's environment / project settings, then restart both. "
                "Or let the server start the game with launch_game.", "NOT_CONFIGURED")
        key = (self.host, self.port, self.token)
        try:
            if key not in _VERIFIED:
                self.verify(timeout)
                _VERIFIED.add(key)
            response = self._exchange({"token": self.token, "method": method, "params": params}, timeout)
        except ToolError as exc:
            if exc.code in ("CONNECTION_FAILED", "BRIDGE_TIMEOUT", "BRIDGE_UNVERIFIED"):
                _VERIFIED.discard(key)  # the game may be gone; prove it again before the next token
            raise
        errors_total = response.get("errors_total")
        if isinstance(errors_total, int) and not isinstance(errors_total, bool):
            self.last_errors_total = errors_total
        if not response.get("ok", False):
            raise ToolError(str(response.get("error", "Unknown bridge error.")),
                            str(response.get("code", "BRIDGE_ERROR")))
        return response.get("result")

    def verify(self, timeout: Optional[float] = None) -> None:
        """Check, without sending the token, that whatever listens on the port knows it.

        The bridge answers hello with HMAC-SHA256(token, prefix + nonce). A program
        that took the port first (before the game, or after it exited) cannot, so
        it never receives the token."""
        nonce = secrets.token_hex(16)
        response = self._exchange({"method": "hello", "nonce": nonce}, timeout)
        result = response.get("result") if response.get("ok") else None
        proof = result.get("proof") if isinstance(result, dict) else None
        if not isinstance(proof, str):
            raise ToolError(
                f"The program on {self.host}:{self.port} did not answer the hello check, so the "
                "token was not sent. Either the game's bridge is older than 0.4.0 (update "
                "addons/godot_idle_mcp from this repository) or another program is using the port.",
                "BRIDGE_UNVERIFIED")
        expected = hmac.new(self.token.encode("utf-8"), (HELLO_PREFIX + nonce).encode("utf-8"),
                            hashlib.sha256).hexdigest()
        if not hmac.compare_digest(proof.lower(), expected):
            raise ToolError(
                f"The program on {self.host}:{self.port} could not prove it knows the token, so the "
                "token was not sent. Either GODOT_IDLE_MCP_TOKEN differs between the MCP server and "
                "the game, or another program is using the port.", "BRIDGE_UNVERIFIED")

    def _exchange(self, payload: dict[str, Any], timeout: Optional[float]) -> dict:
        wait = self.timeout if timeout is None else timeout
        request = json.dumps(payload).encode("utf-8") + b"\n"
        try:
            with socket.create_connection((self.host, self.port), timeout=wait) as sock:
                sock.settimeout(wait)
                sock.sendall(request)
                buf = bytearray()
                while b"\n" not in buf:
                    chunk = sock.recv(262144)
                    if not chunk:
                        break
                    buf.extend(chunk)
                    if len(buf) > MAX_RESPONSE_BYTES:
                        raise ToolError("Bridge response exceeded the 32 MiB safety limit.", "CONNECTION_FAILED")
        except ConnectionRefusedError:
            raise ToolError(
                f"Could not connect to the Godot bridge at {self.host}:{self.port}. "
                "Is the game running in a debug build with the godot_idle_mcp "
                "autoload enabled and GODOT_IDLE_MCP_TOKEN set? (launch_game can "
                "start it for you.)", "CONNECTION_FAILED") from None
        except socket.timeout:
            raise ToolError(
                f"Timed out after {wait:.0f}s waiting for the Godot bridge at "
                f"{self.host}:{self.port}. The game may be frozen or busy; check "
                "game_output / engine_log.", "BRIDGE_TIMEOUT") from None
        except OSError as exc:
            raise ToolError(f"Bridge connection failed: {exc}", "CONNECTION_FAILED") from None

        line = bytes(buf).split(b"\n", 1)[0]
        if not line:
            raise ToolError("Bridge closed the connection without responding.", "CONNECTION_FAILED")
        try:
            response = json.loads(line.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise ToolError("Bridge returned a non-JSON response.", "CONNECTION_FAILED") from None
        if not isinstance(response, dict):
            raise ToolError("Bridge returned a non-JSON response.", "CONNECTION_FAILED")
        return response


# --------------------------------------------------------------------------
# PNG (stdlib only): enough for Godot's RGB8 / RGBA8 screenshots
# --------------------------------------------------------------------------

def png_decode(data: bytes) -> tuple[int, int, bytearray]:
    """Decode an 8-bit grey/RGB/RGBA, non-interlaced PNG into RGBA bytes."""
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ToolError("Not a PNG file.", "BAD_IMAGE")
    pos = 8
    width = height = 0
    bit_depth = color_type = interlace = -1
    idat = bytearray()
    while pos + 8 <= len(data):
        length, kind = struct.unpack(">I4s", data[pos:pos + 8])
        body = data[pos + 8:pos + 8 + length]
        pos += 12 + length
        if kind == b"IHDR":
            width, height, bit_depth, color_type, _, _, interlace = struct.unpack(">IIBBBBB", body)
        elif kind == b"IDAT":
            idat.extend(body)
        elif kind == b"IEND":
            break
    channels = {0: 1, 2: 3, 4: 2, 6: 4}.get(color_type)
    if bit_depth != 8 or channels is None or interlace != 0:
        raise ToolError(
            f"Unsupported PNG (bit depth {bit_depth}, color type {color_type}, "
            f"interlace {interlace}); expected 8-bit RGB/RGBA as Godot saves them.", "BAD_IMAGE")
    if width * height > 40_000_000:
        raise ToolError("PNG too large to compare.", "BAD_IMAGE")
    try:
        raw = zlib.decompress(bytes(idat))
    except zlib.error:
        raise ToolError("Corrupt PNG data.", "BAD_IMAGE") from None
    stride = width * channels
    if len(raw) < height * (stride + 1):
        raise ToolError("Truncated PNG data.", "BAD_IMAGE")
    out = bytearray(width * height * 4)
    prev = bytearray(stride)
    i = 0
    for y in range(height):
        ftype = raw[i]
        line = bytearray(raw[i + 1:i + 1 + stride])
        i += 1 + stride
        if ftype == 1:
            for x in range(channels, stride):
                line[x] = (line[x] + line[x - channels]) & 255
        elif ftype == 2:
            for x in range(stride):
                line[x] = (line[x] + prev[x]) & 255
        elif ftype == 3:
            for x in range(stride):
                left = line[x - channels] if x >= channels else 0
                line[x] = (line[x] + ((left + prev[x]) >> 1)) & 255
        elif ftype == 4:
            for x in range(stride):
                a = line[x - channels] if x >= channels else 0
                b = prev[x]
                c = prev[x - channels] if x >= channels else 0
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                pred = a if pa <= pb and pa <= pc else (b if pb <= pc else c)
                line[x] = (line[x] + pred) & 255
        elif ftype != 0:
            raise ToolError(f"Corrupt PNG (filter {ftype}).", "BAD_IMAGE")
        prev = line
        o = y * width * 4
        if channels == 4:
            out[o:o + width * 4] = line
        elif channels == 3:
            for x in range(width):
                out[o + x * 4:o + x * 4 + 3] = line[x * 3:x * 3 + 3]
                out[o + x * 4 + 3] = 255
        else:
            for x in range(width):
                g = line[x * channels]
                a = line[x * channels + 1] if channels == 2 else 255
                out[o + x * 4:o + x * 4 + 4] = bytes((g, g, g, a))
    return width, height, out


def png_encode(width: int, height: int, rgba: bytes) -> bytes:
    rows = bytearray()
    stride = width * 4
    for y in range(height):
        rows.append(0)
        rows.extend(rgba[y * stride:(y + 1) * stride])

    def chunk(kind: bytes, body: bytes) -> bytes:
        return (struct.pack(">I", len(body)) + kind + body
                + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF))

    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes(rows), 6))
            + chunk(b"IEND", b""))


def compare_images(a: bytes, b: bytes, threshold: int) -> dict[str, Any]:
    """Pixel diff of two PNGs. A pixel differs when any channel moves more
    than threshold (0-255). Returns counts, ratio, bounding box and a diff
    image (differences in red over a dimmed grey copy of a)."""
    wa, ha, pa = png_decode(a)
    wb, hb, pb = png_decode(b)
    if (wa, ha) != (wb, hb):
        return {"same_size": False, "size_a": [wa, ha], "size_b": [wb, hb]}
    diff = bytearray(wa * ha * 4)
    changed = 0
    min_x, min_y, max_x, max_y = wa, ha, -1, -1
    for y in range(ha):
        row = y * wa * 4
        for x in range(wa):
            o = row + x * 4
            if (abs(pa[o] - pb[o]) > threshold or abs(pa[o + 1] - pb[o + 1]) > threshold
                    or abs(pa[o + 2] - pb[o + 2]) > threshold
                    or abs(pa[o + 3] - pb[o + 3]) > threshold):
                changed += 1
                diff[o:o + 4] = b"\xff\x20\x20\xff"
                min_x = min(min_x, x)
                max_x = max(max_x, x)
                min_y = min(min_y, y)
                max_y = max(max_y, y)
            else:
                g = (pa[o] + pa[o + 1] + pa[o + 2]) // 9
                diff[o:o + 4] = bytes((g, g, g, 255))
    total = wa * ha
    return {
        "same_size": True,
        "size": [wa, ha],
        "changed_pixels": changed,
        "changed_ratio": round(changed / total, 6) if total else 0.0,
        "changed_box": [min_x, min_y, max_x - min_x + 1, max_y - min_y + 1] if changed else None,
        "diff_png": png_encode(wa, ha, bytes(diff)) if changed else None,
    }


# --------------------------------------------------------------------------
# Game processes started by launch_game
# --------------------------------------------------------------------------

class GameProcess:
    def __init__(self, proc: subprocess.Popen, port: int, token: str, command: list[str]):
        self.proc = proc
        self.port = port
        self.token = token
        self.command = command
        self.lines: collections.deque = collections.deque(maxlen=OUTPUT_LINES)
        self.next_line = 1
        self.lock = threading.Lock()
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    def _read(self) -> None:
        assert self.proc.stdout is not None
        for raw in self.proc.stdout:
            text = raw.decode("utf-8", "replace").rstrip("\r\n")
            with self.lock:
                self.lines.append((self.next_line, text))
                self.next_line += 1

    def running(self) -> bool:
        return self.proc.poll() is None

    def output(self, since: int = 0, contains: str = "", limit: int = 100) -> dict[str, Any]:
        with self.lock:
            rows = [(n, t) for n, t in self.lines
                    if n > since and (not contains or contains.lower() in t.lower())]
            last = self.next_line - 1
        rows = rows[-limit:]
        return {"lines": [{"n": n, "text": t[:MAX_TEXT]} for n, t in rows], "last_line": last,
                "running": self.running(), "exit_code": self.proc.poll()}

    def stop(self) -> Optional[int]:
        if self.running():
            try:
                os.killpg(self.proc.pid, signal.SIGTERM)
            except (OSError, AttributeError):
                self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(self.proc.pid, signal.SIGKILL)
                except (OSError, AttributeError):
                    self.proc.kill()
                self.proc.wait(timeout=5)
        self.reader.join(timeout=2)
        if self.proc.stdout is not None and not self.reader.is_alive():
            self.proc.stdout.close()
        return self.proc.poll()


# --------------------------------------------------------------------------
# Parameter validation (server-side, before anything reaches the game)
# --------------------------------------------------------------------------

def _num(params: dict, name: str, lo: float, hi: float, default: Optional[float] = None) -> float:
    value = params.get(name, default)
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


def _split_command(value: str) -> list[str]:
    """Shell-style words of an env setting. On Windows a backslash is a path separator, not an escape
    (C:\\Python\\python.exe), so it is read as a forward slash, which Windows takes as well."""
    if os.name == "nt":
        value = value.replace("\\", "/")
    return shlex.split(value)


def _bool(params: dict, name: str, default: bool = False) -> bool:
    value = params.get(name, default)
    if not isinstance(value, bool):
        raise ToolError(f"Parameter '{name}' must be true or false.")
    return value


def _str(params: dict, name: str, max_len: int = 512, required: bool = False) -> Optional[str]:
    value = params.get(name)
    if value is None:
        if required:
            raise ToolError(f"Parameter '{name}' is required.")
        return None
    if not isinstance(value, str) or (required and not value) or len(value) > max_len:
        raise ToolError(f"Parameter '{name}' must be a string of at most {max_len} characters.")
    return value


def _name(params: dict, key: str, required: bool = False) -> Optional[str]:
    value = _str(params, key, 100, required)
    if value is None:
        return None
    if value.lower().endswith(".png"):
        value = value[:-4]
    if not NAME_RE.match(value) or ".." in value:
        raise ToolError(
            f"Parameter '{key}' must be a plain file name (letters in any script, digits, '.', '_', '-'); "
            "files live in the artifacts folder.")
    return value


def _region(params: dict) -> Optional[list[int]]:
    region = params.get("region")
    if region is None:
        return None
    if (not isinstance(region, list) or len(region) != 4
            or not all(isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= MAX_COORD for v in region)
            or region[2] < 1 or region[3] < 1):
        raise ToolError("Parameter 'region' must be [x, y, width, height] in viewport pixels.")
    return region


def _query(params: dict, p: dict) -> None:
    """Node query shared by find_nodes, click, type_text and wait_for."""
    for key, limit in (("path", 512), ("text_match", 200), ("name", 128),
                       ("type", 64), ("group", 64), ("root", 512)):
        value = _str(params, key, limit)
        if value:
            p[key] = value
    for key in ("exact", "visible_only", "interactive_only"):
        if key in params:
            p[key] = _bool(params, key)
    if "index" in params:
        p["index"] = _int(params, "index", 0, 199)


def _has_query(p: dict) -> bool:
    return any(k in p for k in ("path", "text_match", "name", "type", "group"))


def _click_opts(params: dict, p: dict) -> None:
    p["button"] = _int(params, "button", 1, 3, default=1)
    p["double"] = _bool(params, "double")
    p["touch"] = _bool(params, "touch")
    p["hold_ms"] = _int(params, "hold_ms", 0, MAX_HOLD_MS, default=0)


def validate(tool: str, params: dict[str, Any]) -> dict[str, Any]:
    """Return a cleaned parameter dict for the bridge, or raise ToolError."""
    if not isinstance(params, dict):
        raise ToolError("Tool arguments must be a JSON object.")
    p: dict[str, Any] = {}
    if tool in ("ping", "game_info"):
        return p
    if tool == "screenshot":
        region = _region(params)
        if region:
            p["region"] = region
        if "max_width" in params:
            p["max_width"] = _int(params, "max_width", 16, MAX_COORD)
        if "full_resolution" in params:
            p["full_resolution"] = _bool(params, "full_resolution")
        if "scale" in params:
            p["scale"] = _int(params, "scale", 1, 4)
        _name(params, "save_as")
        _bool(params, "return_image", True)
    elif tool == "tap":
        p["x"] = _num(params, "x", 0, MAX_COORD)
        p["y"] = _num(params, "y", 0, MAX_COORD)
        _click_opts(params, p)
    elif tool == "swipe":
        p["x1"] = _num(params, "x1", 0, MAX_COORD)
        p["y1"] = _num(params, "y1", 0, MAX_COORD)
        p["x2"] = _num(params, "x2", 0, MAX_COORD)
        p["y2"] = _num(params, "y2", 0, MAX_COORD)
        p["duration_ms"] = _int(params, "duration_ms", 0, MAX_SWIPE_MS, default=300)
        p["touch"] = _bool(params, "touch", True)
    elif tool == "key":
        name = params.get("name")
        if not isinstance(name, str) or not name:
            raise ToolError("Parameter 'name' must be a key name string, e.g. 'enter' or 'a'.")
        lowered = name.lower()
        if lowered not in ALLOWED_KEYS and not (len(name) == 1 and name.isalnum() and name.isascii()):
            raise ToolError(
                f"Key '{name}' is not allowed. Allowed: {sorted(ALLOWED_KEYS)} "
                "or a single letter/digit. Use type_text for text.")
        p["name"] = lowered if len(name) > 1 else name
        mods = params.get("modifiers", [])
        if not isinstance(mods, list) or not all(isinstance(m, str) and m.lower() in MODIFIERS for m in mods):
            raise ToolError(f"Parameter 'modifiers' must be a list of {sorted(MODIFIERS)}.")
        p["modifiers"] = [m.lower() for m in mods]
        p["hold_ms"] = _int(params, "hold_ms", 0, MAX_HOLD_MS, default=0)
    elif tool == "action":
        p["name"] = _str(params, "name", 128, required=True)
        p["hold_ms"] = _int(params, "hold_ms", 0, MAX_HOLD_MS, default=100)
        p["strength"] = _num(params, "strength", 0.0, 1.0, default=1.0)
    elif tool == "type_text":
        text = params.get("text")
        if not isinstance(text, str) or len(text) > MAX_TEXT:
            raise ToolError(f"Parameter 'text' must be a string of at most {MAX_TEXT} characters.")
        p["text"] = text
        _query(params, p)
        p["clear"] = _bool(params, "clear")
        p["submit"] = _bool(params, "submit")
    elif tool == "select_option":
        _query(params, p)
        if not _has_query(p):
            p["type"] = "OptionButton"  # the first visible dropdown (under root, if given)
        if "item" in params:
            p["item"] = _str(params, "item", 200, required=True)
        elif "item_index" in params:
            p["item_index"] = _int(params, "item_index", 0, 9999)
        else:
            raise ToolError("select_option needs item (the option's text) or item_index.")
    elif tool == "find_nodes":
        _query(params, p)
        p["limit"] = _int(params, "limit", 1, 200, default=50)
    elif tool == "click":
        _query(params, p)
        if not _has_query(p):
            raise ToolError("click needs path or text_match/name/type/group (see find_nodes).")
        _click_opts(params, p)
    elif tool == "wait_for":
        _query(params, p)
        p["timeout_ms"] = _int(params, "timeout_ms", 0, MAX_WAIT_MS, default=10000)
        if "frames" in params:
            p["frames"] = _int(params, "frames", 1, 3600)
        if "ms" in params:
            p["ms"] = _int(params, "ms", 0, MAX_WAIT_MS)
        state = _str(params, "state", 16)
        if state is not None:
            if state not in WAIT_STATES:
                raise ToolError(f"Parameter 'state' must be one of {sorted(WAIT_STATES)}.")
            p["state"] = state
        for key, limit in (("property", 128), ("scene", 512), ("state_key", 256), ("log_contains", 300)):
            value = _str(params, key, limit)
            if value:
                p[key] = value
        if "equals" in params:
            if len(json.dumps(params["equals"])) > 4096:
                raise ToolError("Parameter 'equals' is too large.")
            p["equals"] = params["equals"]
        if "changed" in params:
            p["changed"] = _bool(params, "changed")
        if not (_has_query(p) or any(k in p for k in ("frames", "ms", "scene", "state_key", "log_contains"))):
            raise ToolError(
                "wait_for needs a condition: path/text_match/name/type/group (+ state), "
                "path + property (+ equals/changed), scene, state_key (+ equals/changed), "
                "log_contains, frames or ms.")
        if "property" in p and "path" not in p:
            raise ToolError("wait_for with 'property' needs 'path'.")
        if ("property" in p or "state_key" in p) and "equals" not in p and not p.get("changed"):
            raise ToolError("Give 'equals' (value to wait for) or 'changed': true.")
    elif tool == "ui_audit":
        root = _str(params, "root", 512)
        if root:
            p["root"] = root
        p["limit"] = _int(params, "limit", 1, 500, default=100)
    elif tool == "scene_tree":
        p["max_depth"] = _int(params, "max_depth", 1, 12, default=6)
        p["max_nodes"] = _int(params, "max_nodes", 1, 2000, default=300)
        root = _str(params, "root", 512)
        if root:
            p["root"] = root
        p["visible_only"] = _bool(params, "visible_only")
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
    elif tool == "set_paused":
        if "paused" not in params:
            raise ToolError("Parameter 'paused' (true/false) is required.")
        p["paused"] = _bool(params, "paused")
    elif tool in ("idle_state", "game_state"):
        key = _str(params, "key", 256)
        if key:
            p["key"] = key
    elif tool == "advance_offline":
        p["seconds"] = _num(params, "seconds", 0, MAX_OFFLINE_SECONDS)
    elif tool == "game_command":
        name = _str(params, "name", 64, required=True)
        if not COMMAND_RE.match(name or ""):
            raise ToolError("Parameter 'name' must be a command name (letters, digits, _ . : -).")
        args = params.get("args", {})
        if not isinstance(args, dict) or len(json.dumps(args)) > 16384:
            raise ToolError("Parameter 'args' must be an object (max 16 KiB as JSON).")
        p["name"] = name
        p["args"] = args
    elif tool == "performance":
        p["ms"] = _int(params, "ms", 100, MAX_PERFORMANCE_MS, default=3000)
        p["wait"] = _bool(params, "wait", True)
        if "max_p95_ms" in params:
            _num(params, "max_p95_ms", 0.1, 10000)
    elif tool == "recent_logs":
        p["limit"] = _int(params, "limit", 1, 200, default=50)
    elif tool == "engine_log":
        levels = params.get("levels", [])
        if not isinstance(levels, list) or not all(isinstance(x, str) and x in LOG_LEVELS for x in levels):
            raise ToolError(f"Parameter 'levels' must be a list of {sorted(LOG_LEVELS)}.")
        p["levels"] = levels
        p["since_id"] = _int(params, "since_id", 0, 2**31 - 1, default=0)
        p["limit"] = _int(params, "limit", 1, 500, default=50)
        contains = _str(params, "contains", 300)
        if contains:
            p["contains"] = contains
    else:
        raise ToolError(f"Unknown tool '{tool}'. Call tools/list to see available tools.", "UNKNOWN_TOOL")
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
_INT = {"type": "integer"}
_BOOL = {"type": "boolean"}
_STR = {"type": "string"}
_INSTANCE = {"type": "string",
             "description": "Which running game to talk to (from launch_game / GODOT_IDLE_MCP_INSTANCES). Default 'default'."}
_QUERY = {
    "path": {"type": "string", "description": "Absolute node path, e.g. /root/Main/UI/Start."},
    "text_match": {"type": "string", "description": "Text the player sees on it (button/label/field text or placeholder, rich text, a text meta, or else its tooltip). Case-insensitive substring unless exact=true."},
    "exact": _BOOL,
    "name": {"type": "string", "description": "Node name, wildcards * and ? allowed."},
    "type": {"type": "string", "description": "Godot class (Button, LineEdit...) or script class_name."},
    "group": _STR,
    "root": {"type": "string", "description": "Only search under this node path."},
    "visible_only": {"type": "boolean", "description": "Default true: skip hidden nodes."},
    "interactive_only": {"type": "boolean", "description": "Only enabled buttons, fields, sliders, lists."},
    "index": {"type": "integer", "description": "Which match to use when several match (0 = first)."},
}
_CLICK = {
    "button": {"type": "integer", "description": "1 left (default), 2 right, 3 middle."},
    "double": _BOOL,
    "touch": {"type": "boolean", "description": "Send screen-touch events instead of a mouse click (mobile UIs)."},
    "hold_ms": {"type": "integer", "description": "Keep pressed this long (long-press)."},
}

TOOLS: list[dict[str, Any]] = [
    {
        "name": "ping",
        "description": "Check the bridge is alive. Returns pong and bridge version.",
        "inputSchema": _schema({"instance": _INSTANCE}),
    },
    {
        "name": "game_info",
        "description": "Godot version, current scene, viewport and window size, content scale, FPS, paused, focused/hovered control, the project's input actions, autoloads, and the game's debug commands (if any).",
        "inputSchema": _schema({"instance": _INSTANCE}),
    },
    {
        "name": "screenshot",
        "description": "Capture the game as a PNG. The image is in viewport pixels, the same x/y that tap/click/find_nodes use, even when the game scales its content (full_resolution=true keeps the rendered pixels instead). region crops [x,y,w,h]; max_width shrinks the image (saves tokens); save_as keeps a copy in the artifacts folder; return_image=false only saves.",
        "inputSchema": _schema({
            "instance": _INSTANCE,
            "region": {"type": "array", "items": _INT, "description": "[x, y, width, height]"},
            "max_width": _INT,
            "full_resolution": {"type": "boolean", "description": "Keep the rendered pixels when the game scales its content (image then differs from tap coordinates)."},
            "scale": {"type": "integer", "minimum": 1, "maximum": 4, "description": "Zoom the image 1-4x (nearest neighbour) to read small text in a region."},
            "save_as": {"type": "string", "description": "File name in the artifacts folder (.png added)."},
            "return_image": {"type": "boolean", "description": "Default true."},
        }),
    },
    {
        "name": "screenshot_compare",
        "description": "Visual regression: take a screenshot (or use a saved one) and compare it with a saved baseline in the artifacts folder. Returns changed pixel ratio and box, saves a diff image (changes in red). update_baseline='missing' (default) writes the baseline when there is none yet; 'always' replaces it.",
        "inputSchema": _schema({
            "instance": _INSTANCE,
            "baseline": {"type": "string", "description": "Baseline file name in the artifacts folder."},
            "current": {"type": "string", "description": "Compare this saved file instead of a fresh screenshot."},
            "region": {"type": "array", "items": _INT},
            "threshold": {"type": "integer", "description": "Per-channel tolerance 0-255 (default 16)."},
            "max_changed_ratio": {"type": "number", "description": "Pass if changed ratio <= this (default 0.001)."},
            "update_baseline": {"type": "string", "enum": ["never", "missing", "always"]},
            "return_diff": {"type": "boolean", "description": "Also return the diff image when something changed (default true)."},
        }, ["baseline"]),
    },
    {
        "name": "find_nodes",
        "description": "Find nodes the way a tester describes them: by visible text, name pattern, type or group. Returns path, type, text, rect and center (viewport pixels), disabled/visible. Searches the whole tree, including autoload UI layers.",
        "inputSchema": _schema(dict(_QUERY, instance=_INSTANCE, limit=_INT)),
    },
    {
        "name": "click",
        "description": "Click a node found by path or by what it shows (text_match etc.) with a real pointer click at its center. Errors if it is hidden, disabled or off screen, and warns when another control is under the pointer (overlap / z-order bugs).",
        "inputSchema": _schema(dict(_QUERY, **_CLICK, instance=_INSTANCE)),
    },
    {
        "name": "tap",
        "description": "Click/tap at viewport coordinates (x, y). Mouse click by default; touch=true for touch events. Reports which control was under the pointer. Without x/y but with a target (path, text_match, name, type, group; hotspots too) it taps that target with touch events, like click(..., touch=true).",
        "inputSchema": _schema(dict({"x": _NUM, "y": _NUM, "instance": _INSTANCE}, **_CLICK, **_QUERY)),
    },
    {
        "name": "swipe",
        "description": "Drag from (x1, y1) to (x2, y2) over duration_ms (default 300). Touch drag by default; touch=false drags with the mouse.",
        "inputSchema": _schema(
            {"x1": _NUM, "y1": _NUM, "x2": _NUM, "y2": _NUM, "duration_ms": _INT,
             "touch": _BOOL, "instance": _INSTANCE}, ["x1", "y1", "x2", "y2"]),
    },
    {
        "name": "type_text",
        "description": "Type any text (Unicode, e.g. Chinese) into a field. Pick the field with path/text_match (its placeholder counts) or type into the focused control. clear=true empties it first; submit=true presses enter.",
        "inputSchema": _schema(dict(_QUERY, text=_STR, clear=_BOOL, submit=_BOOL, instance=_INSTANCE), ["text"]),
    },
    {
        "name": "select_option",
        "description": "Pick an entry of a dropdown (OptionButton) the way a player would, without fighting its popup window: find the dropdown with path/text_match (its current text counts), then item (an entry's text, substring unless exact) or item_index. Emits item_selected like a real pick. Returns the entries.",
        "inputSchema": _schema(dict(_QUERY, item=_STR, item_index=_INT, instance=_INSTANCE)),
    },
    {
        "name": "key",
        "description": "Press a key: enter/escape/space/tab/backspace/delete/insert/arrows/home/end/pageup/pagedown/shift/ctrl/alt/meta/f1-f12 or one letter/digit. modifiers=['ctrl'] etc.; hold_ms keeps it down (e.g. walking).",
        "inputSchema": _schema({"name": _STR, "modifiers": {"type": "array", "items": _STR},
                                "hold_ms": _INT, "instance": _INSTANCE}, ["name"]),
    },
    {
        "name": "action",
        "description": "Press a project Input Map action (see game_info.input_actions), e.g. move_left for 800 ms. Works for code that polls Input.is_action_pressed and for input handlers.",
        "inputSchema": _schema({"name": _STR, "hold_ms": _INT, "strength": _NUM, "instance": _INSTANCE}, ["name"]),
    },
    {
        "name": "wait_for",
        "description": "Wait (real time, up to 120 s) until a condition holds instead of guessing sleeps. One of: a node query (path/text_match/...) with state exists|visible (default)|gone|enabled; path + property + equals (or changed=true); scene (res:// path); state_key (dotted key in the game's mcp_get_state) + equals (or changed=true); log_contains (engine log line after the call starts); or plain frames / ms.",
        "inputSchema": _schema(dict(_QUERY, instance=_INSTANCE, state={"type": "string", "enum": sorted(WAIT_STATES)},
                                    property=_STR, equals={}, changed=_BOOL, scene=_STR, state_key=_STR,
                                    log_contains=_STR, frames=_INT, ms=_INT, timeout_ms=_INT)),
    },
    {
        "name": "ui_audit",
        "description": "Check the visible UI for problems a human sees by eye: text cut off by its box, buttons/fields outside the screen, buttons overlapping each other, clickable controls with zero size. Run it after opening each screen/window.",
        "inputSchema": _schema({"root": _STR, "limit": _INT, "instance": _INSTANCE}),
    },
    {
        "name": "scene_tree",
        "description": "Snapshot of the scene tree (name, type, path, visible text) with depth and node-count caps. root picks a subtree (e.g. an autoload such as /root/UI); visible_only skips hidden branches.",
        "inputSchema": _schema(
            {"max_depth": _INT, "max_nodes": _INT, "root": _STR, "visible_only": _BOOL, "instance": _INSTANCE}),
    },
    {
        "name": "node_state",
        "description": "Read named properties of one node by path (read-only, type-safe serialization), plus its text, rect and state.",
        "inputSchema": _schema(
            {"path": _STR, "properties": {"type": "array", "items": _STR}, "instance": _INSTANCE}, ["path"]),
    },
    {
        "name": "game_state",
        "description": "The game's own state summary: mcp_get_state() on the node in group 'mcp_debug' (screen, account, gold, open windows... whatever the game exposes). key picks one dotted path, e.g. 'save.gold'.",
        "inputSchema": _schema({"key": _STR, "instance": _INSTANCE}),
    },
    {
        "name": "game_command",
        "description": "Run one of the game's own debug commands: mcp_command(name, args) on the 'mcp_debug' node (list them in game_info.game_commands). Use for setup shortcuts the game chooses to offer (give gold, jump to a screen); the game decides what exists.",
        "inputSchema": _schema({"name": _STR, "args": {"type": "object"}, "instance": _INSTANCE}, ["name"]),
    },
    {
        "name": "set_time_scale",
        "description": f"Set Engine.time_scale ({MIN_TIME_SCALE}..{MAX_TIME_SCALE}) to fast-forward or slow the game. Timers using real time are unaffected.",
        "inputSchema": _schema({"scale": _NUM, "instance": _INSTANCE}, ["scale"]),
    },
    {
        "name": "set_paused",
        "description": "Pause or resume the scene tree (get_tree().paused), e.g. to freeze a moment for screenshots. The bridge keeps answering while paused.",
        "inputSchema": _schema({"paused": _BOOL, "instance": _INSTANCE}, ["paused"]),
    },
    {
        "name": "idle_state",
        "description": "Same as game_state (kept for idle games): mcp_get_state() on the 'mcp_debug' node.",
        "inputSchema": _schema({"key": _STR, "instance": _INSTANCE}),
    },
    {
        "name": "advance_offline",
        "description": "Call mcp_advance_offline(seconds) on the 'mcp_debug' node to simulate offline earnings without waiting. Max 7 days per call.",
        "inputSchema": _schema({"seconds": _NUM, "instance": _INSTANCE}, ["seconds"]),
    },
    {
        "name": "performance",
        "description": "How smoothly the game runs: FPS, frame time avg/p50/p95/p99/max in ms, frames slower than twice the median, draw calls, node/object/memory counts and how much they grew (leaks). Measures the next ms (default 3000); wait=false looks back at the last ms instead, e.g. right after a fight. max_p95_ms adds passed true/false. With vsync or max_fps on, frame time never drops below the cap.",
        "inputSchema": _schema({"ms": _INT, "wait": _BOOL, "max_p95_ms": _NUM, "instance": _INSTANCE}),
    },
    {
        "name": "run_steps",
        "description": "Run several tool calls in one go and stop at the first failure: steps=[{tool, args}, ...]. Steps that need a node wait up to step_timeout_ms (default 5000) for it to appear. A step also fails when screenshot_compare or performance says passed=false, or the game logs a new engine error (fail_on_engine_errors=false to allow). save_as keeps the steps as a playthrough in the artifacts folder once they all pass; play=<name> runs a saved one again, and 'godot_idle_mcp.py --play' runs it without an agent (CI). Write passwords as ${PLAY_NAME}: read from the environment, never saved. Returns a short result per step; images only from the last step.",
        "inputSchema": _schema({
            "steps": {"type": "array", "items": {
                "type": "object", "properties": {"tool": _STR, "args": {"type": "object"}}, "required": ["tool"]}},
            "play": {"type": "string", "description": "Run this saved playthrough instead of steps."},
            "save_as": {"type": "string", "description": "Name to save the steps under when they all pass."},
            "step_timeout_ms": _INT, "fail_on_engine_errors": _BOOL, "instance": _INSTANCE}),
    },
    {
        "name": "engine_log",
        "description": "Engine errors, warnings and printed lines captured inside the game (SCRIPT ERROR, push_error, push_warning, print). Filter by levels (error/warning/script/shader/print/stderr) and contains; since_id returns only newer entries. Needs Godot 4.5+.",
        "inputSchema": _schema({"levels": {"type": "array", "items": _STR}, "contains": _STR,
                                "since_id": _INT, "limit": _INT, "instance": _INSTANCE}),
    },
    {
        "name": "recent_logs",
        "description": "Recent bridge event log entries (connections, tool calls, errors) and messages the game sent with log_event().",
        "inputSchema": _schema({"limit": _INT, "instance": _INSTANCE}),
    },
    {
        "name": "launch_game",
        "description": "Start the configured Godot project (GODOT_BIN, GODOT_PROJECT) as a debug run with the bridge enabled, wait until the bridge answers, and keep its console output. args go after '--' (the game's own user args, e.g. ['--server=http://127.0.0.1:8080']). Several instances can run at once (e.g. instance='member' for a second client). Restarts an instance that is already running.",
        "inputSchema": _schema({
            "instance": _INSTANCE,
            "args": {"type": "array", "items": _STR, "description": "User args passed after '--'."},
            "resolution": {"type": "string", "description": "Window size like 1280x720 (portrait: 720x1280)."},
            "headless": {"type": "boolean", "description": "No window/renderer (screenshots will fail)."},
            "background": {"type": "boolean", "description": "Open the window far off-screen so it does not cover the user's desktop; it still renders, so screenshots and input work. Default from GODOT_IDLE_MCP_BACKGROUND=1."},
            "clean_user_data": {"type": "boolean", "description": "Start with an empty user:// folder (no saved login, settings or saves from earlier runs)."},
            "port": _INT,
            "wait_ready_ms": {"type": "integer", "description": "How long to wait for the bridge (default 30000)."},
        }),
    },
    {
        "name": "stop_game",
        "description": "Stop a game started with launch_game and return the end of its output.",
        "inputSchema": _schema({"instance": _INSTANCE}),
    },
    {
        "name": "game_output",
        "description": "Console output (stdout+stderr) of a game started with launch_game: engine errors from startup, the game's own print lines. Filter with contains; since_line returns only newer lines.",
        "inputSchema": _schema({"instance": _INSTANCE, "contains": _STR, "since_line": _INT, "limit": _INT}),
    },
]
TOOL_NAMES = {t["name"] for t in TOOLS}
LOCAL_TOOLS = {"launch_game", "stop_game", "game_output", "screenshot_compare", "run_steps"}
# tools that find a node first and do nothing when they cannot, so trying again is safe
WAITING_TOOLS = {"click", "tap", "type_text", "select_option"}
ACTING_TOOLS = WAITING_TOOLS | {"swipe", "key", "action", "game_command"}
NOT_THERE_YET = {"NODE_NOT_FOUND", "ITEM_NOT_FOUND", "NOT_VISIBLE", "DISABLED", "OUT_OF_VIEW"}


# --------------------------------------------------------------------------
# Steps and playthrough files
# --------------------------------------------------------------------------

def check_steps(steps: Any) -> list:
    """Check a list of steps before anything runs, so a typo in step 9 does not
    show up after eight clicks."""
    if not isinstance(steps, list) or not 1 <= len(steps) <= MAX_STEPS:
        raise ToolError(f"'steps' must be a list of 1 to {MAX_STEPS} steps.")
    for number, step in enumerate(steps, start=1):
        if not isinstance(step, dict) or not isinstance(step.get("args", {}), dict) or set(step) - {"tool", "args"}:
            raise ToolError(f'Step {number} must look like {{"tool": "click", "args": {{"text_match": "OK"}}}}.')
        tool = step.get("tool")
        # a list or object here cannot be looked up in a set
        if not isinstance(tool, str) or tool not in TOOL_NAMES or tool == "run_steps":
            raise ToolError(f"Step {number}: '{tool}' is not a tool that run_steps can run.")
    return steps


def load_play(path: str) -> list:
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        raise ToolError(f"Could not read the playthrough {path}: {exc}", "FILE_NOT_FOUND") from None
    if not isinstance(data, dict) or data.get("version") != 1:
        raise ToolError(f"{path} is not a playthrough this version can read (expected \"version\": 1).")
    return check_steps(data.get("steps"))


def expand_vars(value: Any, env: dict) -> Any:
    """Fill in ${PLAY_...} from the environment. Only that prefix: steps must not
    be able to read other variables, such as API keys."""
    if isinstance(value, dict):
        return {k: expand_vars(v, env) for k, v in value.items()}
    if isinstance(value, list):
        return [expand_vars(v, env) for v in value]
    if not isinstance(value, str):
        return value

    def fill(match: "re.Match") -> str:
        if match.group(1) not in env:
            raise ToolError(f"Set the environment variable {match.group(1)}.", "NOT_CONFIGURED")
        return env[match.group(1)]

    return PLAY_VAR_RE.sub(fill, value)


# --------------------------------------------------------------------------
# Server state: instances, launched games, artifacts
# --------------------------------------------------------------------------

def _tool_text(text: str, is_error: bool = False) -> dict:
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


def _tool_error(code: str, message: str, note: str = "", next_tool: Optional[dict] = None) -> dict:
    """An error result: the text starts with the code; structuredContent carries code,
    message and the suggested next tool for clients that read it."""
    nxt = next_tool or NEXT_TOOL.get(code)
    text = f"{code}: {message}"
    if nxt:
        text += f"\nNext: {nxt['tool']} ({nxt['why']})."
    error: dict[str, Any] = {"code": code, "message": message}
    if nxt:
        error["next"] = nxt
    return {"content": [{"type": "text", "text": text + note}], "isError": True,
            "structuredContent": {"error": error}}


def _json(data: Any) -> str:
    # compact: node lists and trees are read by a model, not a person
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def _result(msg_id: Any, result: Any) -> dict:
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def _error(msg_id: Any, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": msg_id,
            "error": {"code": code, "message": message}}


CONNECTION_FAILURES = ("CONNECTION_FAILED", "BRIDGE_TIMEOUT")
AUDIO_NOISE_RE = re.compile(r"^ALSA lib |drivers/(alsa|pulseaudio)/|All audio drivers failed|at: initialize \(servers/audio/")
CPP_FRAME_RE = re.compile(r"^\[\d+\] (?!.*res://)")  # C++ frames; GDScript frames name res://


def startup_errors(lines: list[str]) -> tuple[list[str], int]:
    """ERROR/WARNING-ish lines from the first output, minus audio-driver noise
    (headless and CI machines have no sound card; Godot then uses the dummy
    driver and the game is fine). Returns (errors, number of noise lines)."""
    errors: list[str] = []
    noise = 0
    for i, text in enumerate(lines):
        nxt = lines[i + 1] if i + 1 < len(lines) else ""
        if AUDIO_NOISE_RE.search(text) or (text.startswith(("ERROR", "WARNING")) and AUDIO_NOISE_RE.search(nxt)):
            noise += 1
            continue
        if text.startswith(("ERROR", "SCRIPT ERROR", "USER ERROR")):
            errors.append(text + (" " + nxt.strip() if nxt.strip().startswith("at:") else ""))
    return errors, noise


def crash_report(instance: str, code: Optional[int], lines: list[str]) -> str:
    """One readable paragraph about a game that stopped: exit code / signal and
    the script error and backtrace that led to it (C++ frames left out)."""
    sig = None
    for text in lines:
        m = re.search(r"crashed with signal (\d+)", text)
        if m:
            sig = int(m.group(1))
    if code is not None and code < 0:
        sig = sig or -code
    head = f"The game (instance '{instance}') is no longer running: exit code {code}"
    if sig:
        try:
            head += f", crashed with signal {sig} ({signal.Signals(sig).name})"
        except ValueError:
            head += f", crashed with signal {sig}"
    head += "."
    crash_at = next((i for i, t in enumerate(lines) if "handle_crash" in t), len(lines))
    start = crash_at
    for i in range(crash_at - 1, max(-1, crash_at - 40), -1):
        if lines[i].startswith(("ERROR", "SCRIPT ERROR", "USER ERROR")):
            start = i
            break
    detail = [t for t in lines[start:crash_at] if t.strip() and not CPP_FRAME_RE.match(t.strip())]
    if not detail:
        detail = [t for t in lines[-12:] if t.strip() and not CPP_FRAME_RE.match(t.strip())]
    return (head + " Relaunch it with launch_game.\nLast error before it stopped:\n" + "\n".join(detail[:20]))


class Server:
    def __init__(self, bridge_factory: Optional[Callable[[str], BridgeClient]] = None,
                 env: Optional[dict] = None):
        self.env = dict(os.environ if env is None else env)
        self.host = self.env.get("GODOT_IDLE_MCP_HOST", "127.0.0.1")
        self.base_port = int(self.env.get("GODOT_IDLE_MCP_PORT", "6510"))
        self.token = self.env.get("GODOT_IDLE_MCP_TOKEN", "")
        self.ports: dict[str, int] = {"default": self.base_port}
        for item in self.env.get("GODOT_IDLE_MCP_INSTANCES", "").split(","):
            if "=" in item:
                name, _, port = item.partition("=")
                name = name.strip().lower()
                if INSTANCE_RE.match(name) and port.strip().isdigit():
                    self.ports[name] = int(port)
        self.artifacts = os.path.abspath(self.env.get("GODOT_IDLE_MCP_ARTIFACTS", "godot-mcp-artifacts"))
        self.games: dict[str, GameProcess] = {}
        self.seen_errors: dict[str, int] = {}
        self._factory = bridge_factory

    # -- instances --------------------------------------------------------

    @staticmethod
    def instance(arguments: dict) -> str:
        name = arguments.get("instance", "default")
        if not isinstance(name, str) or not INSTANCE_RE.match(name):
            raise ToolError("Parameter 'instance' must be a short lowercase name (a-z, 0-9, _ -).")
        return name

    def bridge(self, instance: str) -> BridgeClient:
        if self._factory is not None:
            return self._factory(instance)
        game = self.games.get(instance)
        if game is not None:
            return BridgeClient(self.host, game.port, game.token)
        if instance not in self.ports:
            raise ToolError(
                f"Unknown instance '{instance}'. Known: {sorted(set(self.ports) | set(self.games))}. "
                "Start it with launch_game(instance=...) or list it in GODOT_IDLE_MCP_INSTANCES.", "INSTANCE_NOT_FOUND")
        return BridgeClient(self.host, self.ports[instance], self.token)

    def _error_note(self, instance: str, client: Optional[BridgeClient]) -> str:
        total = client.last_errors_total if client else None
        if total is None or total < 0:
            return ""
        seen = self.seen_errors.get(instance, 0)
        self.seen_errors[instance] = total
        new = total - seen
        if new > 0:
            return (f"\n\n⚠ {new} new engine error(s) in the game since the last check "
                    f"({total} so far). Read them with engine_log(levels=['error','script']).")
        return ""

    def _exit_note(self, instance: str, wait: bool) -> str:
        """When a game this server started has died, say so (exit code, signal, the
        script error and GDScript backtrace before the crash) instead of a bare
        connection error."""
        game = self.games.get(instance)
        if game is None:
            return ""
        if wait and game.running():
            try:
                game.proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                return ""
        if game.running():
            return ""
        game.reader.join(timeout=2)
        return crash_report(instance, game.proc.poll(), [l["text"] for l in game.output(limit=OUTPUT_LINES)["lines"]])

    # -- artifacts --------------------------------------------------------

    def artifact_path(self, name: str) -> str:
        os.makedirs(self.artifacts, exist_ok=True)
        path = os.path.abspath(os.path.join(self.artifacts, name + ".png"))
        if os.path.dirname(path) != self.artifacts:
            raise ToolError("Bad artifact name.")
        return path

    def _write(self, name: str, data: bytes) -> str:
        path = self.artifact_path(name)
        with open(path, "wb") as fh:
            fh.write(data)
        return path

    def _read(self, name: str) -> bytes:
        path = self.artifact_path(name)
        if not os.path.isfile(path):
            raise ToolError(f"No file '{name}.png' in the artifacts folder ({self.artifacts}).", "FILE_NOT_FOUND")
        with open(path, "rb") as fh:
            return fh.read()

    # -- dispatch ---------------------------------------------------------

    def call_tool(self, name: str, arguments: dict) -> dict:
        if name not in TOOL_NAMES:
            return _tool_error("UNKNOWN_TOOL", f"Unknown tool '{name}'. Available: {sorted(TOOL_NAMES)}")
        if not isinstance(arguments, dict):
            return _tool_error("BAD_REQUEST", "Tool arguments must be a JSON object.")
        client: Optional[BridgeClient] = None
        instance = "default"
        try:
            instance = self.instance(arguments)
            if name in LOCAL_TOOLS:
                return getattr(self, "_tool_" + name)(instance, arguments)
            if name == "tap" and "x" not in arguments and "y" not in arguments \
                    and any(k in arguments for k in ("path", "text_match", "name", "type", "group")):
                # a tap on a target: click it with touch events unless the caller says otherwise
                name, arguments = "click", dict(arguments, touch=arguments.get("touch", True))
            params = validate(name, arguments)
            client = self.bridge(instance)
            method = "game_state" if name == "idle_state" else name
            result = client.call(method, params, timeout=self._timeout(name, params))
        except ToolError as exc:
            gone = self._exit_note(instance, wait=exc.code in CONNECTION_FAILURES)
            if gone:
                return _tool_error("GAME_EXITED", gone)
            return _tool_error(exc.code, str(exc), self._error_note(instance, client), exc.next_tool)
        note = self._error_note(instance, client)
        if name == "performance" and "max_p95_ms" in arguments:
            result = dict(result, passed=result["frame_ms"]["p95"] <= arguments["max_p95_ms"],
                          max_p95_ms=arguments["max_p95_ms"])
        if name == "screenshot" and isinstance(result, dict) and result.get("png_base64"):
            return self._screenshot_result(arguments, result, note)
        return _tool_text(_json(result) + note)

    @staticmethod
    def _timeout(name: str, params: dict) -> float:
        if name == "wait_for":
            return (max(params.get("timeout_ms", 0), params.get("ms", 0)) / 1000.0 + 10.0
                    + params.get("frames", 0) / 10.0)
        if name in ("key", "action", "tap", "click"):
            return params.get("hold_ms", 0) / 1000.0 * 2 + 10.0
        if name == "performance":
            return params["ms"] / 1000.0 + 15.0
        if name == "swipe":
            return params.get("duration_ms", 0) / 1000.0 + 10.0
        if name in ("screenshot", "game_command", "ui_audit", "find_nodes"):
            return 30.0
        return 10.0

    def _screenshot_result(self, arguments: dict, result: dict, note: str) -> dict:
        save_as = _name(arguments, "save_as")
        want_image = _bool(arguments, "return_image", True)
        text = f"Screenshot {result.get('width')}x{result.get('height')}"
        ppu = result.get("pixels_per_unit", 1)
        if ppu not in (None, 1, 1.0):
            text += (f"; viewport is {result.get('viewport_width')}x{result.get('viewport_height')}, "
                     f"{ppu} image pixels per tap/click coordinate (divide image x/y by {ppu})")
        elif arguments.get("region"):
            text += " = viewport pixels"
        else:
            text += " = viewport pixels (image x/y are tap/click coordinates)"
        if (result.get("native_width"), result.get("native_height")) != (result.get("width"), result.get("height")) \
                and ppu in (1, 1.0) and not arguments.get("region"):
            text += f"; rendered at {result.get('native_width')}x{result.get('native_height')}, scaled to the viewport"
        region = arguments.get("region")
        if isinstance(region, list) and len(region) == 4:
            text += (f"; region crop: add ({region[0]}, {region[1]}) to image x/y"
                     + (" after dividing by the zoom" if ppu not in (None, 1, 1.0) else "")
                     + " to get tap/click coordinates")
        if save_as:
            text += f". Saved to {self._write(save_as, base64.b64decode(result['png_base64']))}"
        content: list[dict] = []
        if want_image:
            content.append({"type": "image", "data": result["png_base64"], "mimeType": "image/png"})
        content.append({"type": "text", "text": text + "." + note})
        return {"content": content, "isError": False}

    # -- local tools ------------------------------------------------------

    def _tool_screenshot_compare(self, instance: str, arguments: dict) -> dict:
        baseline = _name(arguments, "baseline", required=True)
        current_name = _name(arguments, "current")
        threshold = _int(arguments, "threshold", 0, 255, default=16)
        max_ratio = _num(arguments, "max_changed_ratio", 0.0, 1.0, default=0.001)
        update = arguments.get("update_baseline", "missing")
        if update not in ("never", "missing", "always"):
            raise ToolError("update_baseline must be never, missing or always.")
        return_diff = _bool(arguments, "return_diff", True)
        region = _region(arguments)
        note = ""
        if current_name:
            current = self._read(current_name)
        else:
            client = self.bridge(instance)
            try:
                result = client.call("screenshot", {"region": region} if region else {}, timeout=30.0)
            finally:
                note = self._error_note(instance, client)
            current = base64.b64decode(result["png_base64"])
            self._write(baseline + ".current", current)
        base_path = self.artifact_path(baseline)
        if update == "always" or (update == "missing" and not os.path.isfile(base_path)):
            self._write(baseline, current)
            return _tool_text(_json({"baseline_written": base_path,
                                     "note": "No comparison: the current screenshot is now the baseline."}) + note)
        cmp = compare_images(self._read(baseline), current, threshold)
        if not cmp["same_size"]:
            return _tool_text(_json({"passed": False, "reason": "size differs",
                                     "baseline_size": cmp["size_a"], "current_size": cmp["size_b"]}) + note)
        diff_png = cmp.pop("diff_png")
        out = dict(cmp, passed=cmp["changed_ratio"] <= max_ratio, threshold=threshold,
                   max_changed_ratio=max_ratio, baseline=base_path)
        content: list[dict] = []
        if diff_png:
            out["diff"] = self._write(baseline + ".diff", diff_png)
            if return_diff:
                content.append({"type": "image", "data": base64.b64encode(diff_png).decode(),
                                "mimeType": "image/png"})
        content.append({"type": "text", "text": _json(out) + note})
        return {"content": content, "isError": False}

    # -- several steps, and playthroughs ------------------------------------

    def play_path(self, name: str) -> str:
        return self.artifact_path(name)[:-len(".png")] + ".play.json"

    def _tool_run_steps(self, instance: str, arguments: dict) -> dict:
        play = _name(arguments, "play")
        save_as = _name(arguments, "save_as")
        if (play is None) == (arguments.get("steps") is None):
            raise ToolError("run_steps needs either 'steps' or 'play'.")
        if play:
            if save_as:
                raise ToolError("'save_as' goes with 'steps', not with 'play'.")
            path = self.play_path(play)
            if not os.path.isfile(path):
                raise ToolError(f"No playthrough '{play}' in the artifacts folder ({self.artifacts}).", "FILE_NOT_FOUND")
            steps = load_play(path)
        else:
            steps = check_steps(arguments["steps"])
        report = self.run_steps(
            steps, instance, _int(arguments, "step_timeout_ms", 0, MAX_WAIT_MS, default=5000),
            _bool(arguments, "fail_on_engine_errors", True), time.monotonic() + MAX_RUN_SECONDS)
        images = report.pop("images")
        error = report.pop("error", None)
        if save_as and not error:
            path = self.play_path(save_as)
            with open(path, "w", encoding="utf-8") as fh:
                json.dump({"version": 1, "steps": steps}, fh, ensure_ascii=False, indent=2)
                fh.write("\n")
            report["saved"] = path
            if report.pop("typed_secret", None):
                report["warning"] = ("The saved file holds a password as plain text. Write it as ${PLAY_PASSWORD} in "
                                     "steps and set that environment variable, then save again.")
        report.pop("typed_secret", None)
        if error:
            out = _tool_error(error["code"], f"Step {error['step']} ({error['tool']}) failed: {error['message']}")
            out["content"][0]["text"] += "\n\n" + _json(report)
        else:
            out = _tool_text(_json(report))
        out["content"] = images + out["content"]
        return out

    def run_steps(self, steps: list, instance: str = "default", step_timeout_ms: int = 5000,
                  fail_on_engine_errors: bool = True, deadline: Optional[float] = None,
                  on_step: Optional[Callable[[dict], None]] = None) -> dict:
        """Run steps in order until one fails. error is set when one did."""
        report: dict[str, Any] = {"passed": True, "total": len(steps), "results": [], "images": []}
        for number, step in enumerate(steps, start=1):
            tool = step["tool"]
            started = time.monotonic()
            error = None
            out: dict = {"content": []}
            if deadline is not None and started > deadline:
                error = {"code": "TIMEOUT", "message": f"run_steps stops after {MAX_RUN_SECONDS} s; split the steps."}
            else:
                try:
                    args = expand_vars(step.get("args", {}), self.env)
                    args.setdefault("instance", instance)
                    seen = self.seen_errors.get(args["instance"], 0) if isinstance(args["instance"], str) else 0
                    out = self._run_step(tool, args, started + step_timeout_ms / 1000.0)
                    error = self._step_error(tool, args, out, seen, fail_on_engine_errors)
                except ToolError as exc:
                    error = {"code": exc.code, "message": str(exc)}
            text = out["content"][-1]["text"] if out["content"] else ""
            row = {"step": number, "tool": tool, "ok": error is None,
                   "ms": round((time.monotonic() - started) * 1000)}
            if not error:
                row["result"] = text if len(text) <= 300 else text[:300] + "…"
            report["results"].append(row)
            report["images"] = [c for c in out["content"] if c["type"] == "image"]
            if tool == "type_text" and '"text_now":"•' in text \
                    and not PLAY_VAR_RE.search(str(step.get("args", {}).get("text", ""))):
                report["typed_secret"] = True
            if on_step:
                on_step(dict(row, message=error["message"] if error else ""))
            if error:
                report["passed"] = False
                report["error"] = dict(error, step=number, tool=tool)
                break
        return report

    def _run_step(self, tool: str, args: dict, retry_until: float) -> dict:
        while True:
            out = self.call_tool(tool, args)
            code = out.get("structuredContent", {}).get("error", {}).get("code")
            if tool not in WAITING_TOOLS or code not in NOT_THERE_YET or time.monotonic() >= retry_until:
                return out
            time.sleep(0.1)

    def _step_error(self, tool: str, args: dict, out: dict, seen: int, engine_errors: bool) -> Optional[dict]:
        text = out["content"][-1]["text"] if out["content"] else ""
        if out["isError"]:
            error = out.get("structuredContent", {}).get("error")
            return error if error else {"code": "STEP_FAILED", "message": text}
        try:
            data = json.loads(text.split("\n\n⚠")[0])
        except ValueError:
            data = None
        if not isinstance(data, dict):
            data = {}
        if tool in ("screenshot_compare", "performance") and data.get("passed") is False:
            return {"code": "STEP_FAILED", "message": text}
        if not engine_errors:
            return None
        if tool == "launch_game":
            if data.get("startup_errors"):
                return {"code": "STEP_FAILED", "message": "engine errors at startup: " + " | ".join(data["startup_errors"])}
            return None
        if tool in ACTING_TOOLS:
            # the game may only handle the input a frame later; look again before moving on
            self.call_tool("wait_for", {"frames": 2, "instance": args["instance"]})
        if self.seen_errors.get(args["instance"], 0) > seen:
            return {"code": "STEP_FAILED", "message": "the game logged new engine errors. " + self._latest_errors(args["instance"])}
        return None

    def _latest_errors(self, instance: str) -> str:
        try:
            log = self.bridge(instance).call("engine_log", {"levels": ["error", "script"], "limit": 3}, timeout=10.0)
            return " | ".join(f"{e.get('text', '')} ({e.get('where', '')})" for e in log["entries"])
        except (ToolError, KeyError, TypeError):
            return "Read them with engine_log."

    def _tool_launch_game(self, instance: str, arguments: dict) -> dict:
        project = self.env.get("GODOT_PROJECT", "")
        if not project or not os.path.isfile(os.path.join(project, "project.godot")):
            raise ToolError("Set GODOT_PROJECT (a folder with project.godot) in the MCP server's env to use launch_game.", "NOT_CONFIGURED")
        args = arguments.get("args", [])
        if (not isinstance(args, list) or len(args) > MAX_LAUNCH_ARGS
                or not all(isinstance(a, str) and 0 < len(a) <= 300 and "\x00" not in a for a in args)):
            raise ToolError(f"Parameter 'args' must be a list of up to {MAX_LAUNCH_ARGS} strings (300 chars each).")
        resolution = _str(arguments, "resolution", 16)
        if resolution and not RESOLUTION_RE.match(resolution):
            raise ToolError("Parameter 'resolution' must look like 1280x720.")
        headless = _bool(arguments, "headless")
        background = _bool(arguments, "background", default=self.env.get("GODOT_IDLE_MCP_BACKGROUND", "") == "1")
        clean = _bool(arguments, "clean_user_data")
        wait_ms = _int(arguments, "wait_ready_ms", 0, MAX_WAIT_MS, default=30000)
        if "port" in arguments:
            port = _int(arguments, "port", 1024, 65535)
        else:
            port = self.ports.get(instance) or self._free_port()
        if instance in self.games:
            self.games.pop(instance).stop()
        token = self.token or secrets.token_hex(16)
        command = _split_command(self.env.get("GODOT_IDLE_MCP_WRAPPER", ""))
        command += [self.env.get("GODOT_BIN", "godot"), "--path", project]
        command += _split_command(self.env.get("GODOT_IDLE_MCP_GODOT_ARGS", ""))
        if headless:
            command.append("--headless")
        if resolution:
            command += ["--resolution", resolution]
        if background and not headless:
            # off every monitor: the window still renders (screenshots, input) but stays out of the user's way
            command += ["--position", "-20000,-20000"]
        if args:
            command += ["--"] + args  # user args only: the game reads them, Godot does not
        child_env = dict(self.env, GODOT_IDLE_MCP_TOKEN=token, GODOT_IDLE_MCP_PORT=str(port))
        user_data = None
        if clean:
            # user:// lives under XDG_DATA_HOME (Linux) / APPDATA (Windows): point both at an
            # empty folder so saved logins, settings and saves from earlier runs don't leak in
            user_data = tempfile.mkdtemp(prefix=f"godot-mcp-{instance}-")
            child_env["XDG_DATA_HOME"] = user_data
            child_env["APPDATA"] = user_data
        try:
            proc = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, env=child_env, start_new_session=True)
        except OSError as exc:
            raise ToolError(f"Could not start Godot ({command[0]}): {exc}", "NOT_CONFIGURED") from None
        game = GameProcess(proc, port, token, command)
        self.games[instance] = game
        self.ports[instance] = port
        self.seen_errors.pop(instance, None)
        deadline = time.time() + wait_ms / 1000.0
        client = BridgeClient(self.host, port, token, timeout=2.0)
        info = None
        while time.time() < deadline:
            if not game.running():
                game.reader.join(timeout=2)
                tail = game.output(limit=40)
                del self.games[instance]
                raise ToolError(f"Godot exited with code {proc.poll()} before the bridge answered. "
                                "Last output:\n" + "\n".join(l["text"] for l in tail["lines"]), "GAME_EXITED")
            try:
                info = client.call("game_info", {})
                break
            except ToolError as exc:
                if exc.code == "BRIDGE_UNVERIFIED":
                    # something else answers on the game's port: stop here, the token was not sent
                    game.stop()
                    del self.games[instance]
                    raise
                time.sleep(0.3)
        out: dict[str, Any] = {"instance": instance, "port": port, "pid": proc.pid,
                               "command": " ".join(shlex.quote(c) for c in command), "ready": info is not None}
        if user_data:
            out["user_data"] = user_data
        if info is None:
            tail = game.output(limit=20)
            out["note"] = ("The bridge did not answer in time. Is the godot_idle_mcp autoload enabled in the "
                           "project? Last output: " + " | ".join(l["text"] for l in tail["lines"]))
        else:
            self.seen_errors[instance] = client.last_errors_total or 0
            out["game_info"] = {k: info.get(k) for k in ("godot_version", "current_scene", "viewport_width",
                                                        "viewport_height", "engine_log", "has_mcp_debug")}
            errors, noise = startup_errors([l["text"] for l in game.output(limit=OUTPUT_LINES)["lines"]])
            if errors:
                out["startup_errors"] = errors[-10:]
            if noise:
                out["startup_noise_skipped"] = (f"{noise} line(s) from the audio driver (no sound device here; "
                                                "Godot falls back to the dummy driver). See game_output for all.")
        return _tool_text(_json(out), is_error=info is None)

    @staticmethod
    def _free_port() -> int:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            return s.getsockname()[1]

    def _game(self, instance: str) -> GameProcess:
        game = self.games.get(instance)
        if game is None:
            raise ToolError(f"No game started with launch_game as instance '{instance}'. "
                            f"Started: {sorted(self.games)}", "INSTANCE_NOT_FOUND")
        return game

    def _tool_stop_game(self, instance: str, arguments: dict) -> dict:
        game = self._game(instance)
        code = game.stop()
        del self.games[instance]
        tail = game.output(limit=20)
        return _tool_text(_json({"instance": instance, "exit_code": code,
                                 "last_output": [l["text"] for l in tail["lines"]]}))

    def _tool_game_output(self, instance: str, arguments: dict) -> dict:
        game = self._game(instance)
        since = _int(arguments, "since_line", 0, 2**31 - 1, default=0)
        limit = _int(arguments, "limit", 1, 1000, default=100)
        contains = _str(arguments, "contains", 300) or ""
        return _tool_text(_json(game.output(since, contains, limit)))

    def stop_all(self) -> None:
        for game in list(self.games.values()):
            try:
                game.stop()
            except Exception:  # noqa: BLE001 - best effort at exit
                pass
        self.games.clear()

    # -- MCP --------------------------------------------------------------

    def handle_message(self, msg: Any) -> Optional[dict]:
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
            return _result(msg_id, self.call_tool(name, arguments))
        return _error(msg_id, -32601, f"Method not found: {method}")


def handle_message(msg: Any, bridge_factory: Callable[[], BridgeClient]) -> Optional[dict]:
    """0.1.0 entry point, kept for callers that pass a single-bridge factory."""
    return Server(bridge_factory=lambda _instance: bridge_factory()).handle_message(msg)


def play_files(server: Server, paths: list, step_timeout_ms: int = 5000) -> int:
    """Replay playthrough files, each in a freshly started game. 0 = all passed,
    1 = a step failed, 2 = a file could not be read."""
    try:
        plays = [(path, load_play(path)) for path in paths]
    except ToolError as exc:
        print(f"{exc}", file=sys.stderr)
        return 2
    failed = 0
    for path, steps in plays:
        if not any(s["tool"] == "launch_game" for s in steps) and server.env.get("GODOT_PROJECT"):
            steps = [{"tool": "launch_game", "args": {"clean_user_data": True}}] + steps
        if any(s["tool"] == "launch_game" for s in steps):
            server.ports.clear()  # free ports, so a game that is already open does not get in the way
        print(f"{path}", flush=True)

        def show(row: dict) -> None:
            print(f"  {'ok  ' if row['ok'] else 'FAIL'} {row['step']:>3} {row['tool']} ({row['ms']} ms)", flush=True)
            if row["message"]:
                print("       " + row["message"].replace("\n", "\n       "), flush=True)

        try:
            report = server.run_steps(steps, step_timeout_ms=step_timeout_ms, on_step=show)
        finally:
            server.stop_all()
        failed += not report["passed"]
    print(f"{len(plays) - failed} of {len(plays)} playthroughs passed")
    return 1 if failed else 0


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(description="MCP server for play-testing Godot games (stdio).")
    parser.add_argument("--play", nargs="+", metavar="FILE",
                        help="replay saved playthroughs as tests instead of serving MCP")
    parser.add_argument("--step-timeout-ms", type=int, default=5000,
                        help="with --play: how long a step waits for its node (default 5000)")
    options = parser.parse_args(argv)
    server = Server()
    atexit.register(server.stop_all)

    def _terminate(*_: Any) -> None:
        server.stop_all()
        sys.exit(0)

    signal.signal(signal.SIGTERM, _terminate)
    if options.play:
        return play_files(server, options.play, options.step_timeout_ms)
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            response: Optional[dict] = _error(None, -32700, "Parse error: invalid JSON.")
        else:
            response = server.handle_message(msg)
        if response is not None:
            sys.stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
            sys.stdout.flush()
    server.stop_all()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
