"""Tests for the godot-idle-mcp server with a mock Godot bridge.

Run from the project root:  python3 -m unittest discover -s tests -v
(The live tests in test_godot_live.py are skipped unless GODOT_BIN is set.)
"""

import base64
import hashlib
import hmac
import json
import os
import socket
import struct
import subprocess
import sys
import tempfile
import textwrap
import threading
import unittest
import zlib

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "server"))
import godot_idle_mcp as mcp  # noqa: E402

TOKEN = "test-token-123"


def hello_proof(token, nonce):
    return hmac.new(token.encode(), (mcp.HELLO_PREFIX + nonce).encode(), hashlib.sha256).hexdigest()


class Listener(threading.Thread):
    """A program on a port that is not the game's bridge: records what it gets."""

    def __init__(self, reply, port=0):
        super().__init__(daemon=True)
        self.reply = reply
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", port))
        self.sock.listen(5)
        self.port = self.sock.getsockname()[1]
        self.requests = []

    def run(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            with conn:
                data = b""
                while b"\n" not in data:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    data += chunk
                if data:
                    req = json.loads(data.split(b"\n")[0])
                    self.requests.append(req)
                    conn.sendall((json.dumps(self.reply(req)) + "\n").encode())

    def stop(self):
        self.sock.close()
FAKE_PNG = base64.b64encode(mcp.png_encode(2, 2, b"\x00\x00\x00\xff" * 4)).decode()


class MockBridge(threading.Thread):
    """Minimal stand-in for the GDScript bridge: token check + canned tools."""

    def __init__(self):
        super().__init__(daemon=True)
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(5)
        self.port = self.sock.getsockname()[1]
        self.requests = []
        self.errors_total = 0

    def run(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            with conn:
                data = b""
                while b"\n" not in data:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    data += chunk
                if not data:
                    continue
                req = json.loads(data.split(b"\n")[0])
                self.requests.append(req)
                if req.get("method") == "hello" and "token" not in req:
                    resp = {"ok": True, "result": {"proof": hello_proof(TOKEN, req["nonce"]),
                                                   "bridge_version": "0.4.0"}}
                elif req.get("token") != TOKEN:
                    resp = {"ok": False, "error": "Invalid token."}
                elif req["method"] == "ping":
                    resp = {"ok": True, "result": {"pong": True, "bridge_version": "0.3.0"}}
                elif req["method"] == "screenshot":
                    resp = {"ok": True, "result": {
                        "png_base64": FAKE_PNG, "width": 2, "height": 2,
                        "viewport_width": 2, "viewport_height": 2}}
                elif req["method"] == "game_state":
                    resp = {"ok": False, "error": "game state not implemented: ...", "code": "NOT_IMPLEMENTED"}
                else:
                    resp = {"ok": True, "result": {"method": req["method"],
                                                   "params": req["params"]}}
                resp["errors_total"] = self.errors_total
                conn.sendall((json.dumps(resp) + "\n").encode())

    def stop(self):
        self.sock.close()


class ServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bridge = MockBridge()
        cls.bridge.start()
        cls.tmp = tempfile.mkdtemp(prefix="godot-idle-mcp-test-")

    @classmethod
    def tearDownClass(cls):
        cls.bridge.stop()

    def server(self, token=TOKEN, port=None):
        return mcp.Server(
            bridge_factory=lambda _i: mcp.BridgeClient("127.0.0.1", port or self.bridge.port, token, timeout=3),
            env={"GODOT_IDLE_MCP_ARTIFACTS": os.path.join(self.tmp, "artifacts")})

    def call(self, name, arguments=None, server=None, **kw):
        server = server or self.server(**kw)
        resp = server.handle_message(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
             "params": {"name": name, "arguments": arguments or {}}})
        return resp["result"]

    def test_initialize(self):
        resp = self.server().handle_message(
            {"jsonrpc": "2.0", "id": 0, "method": "initialize",
             "params": {"protocolVersion": "2024-11-05"}})
        self.assertEqual(resp["result"]["protocolVersion"], "2024-11-05")
        self.assertEqual(resp["result"]["serverInfo"]["name"], "godot-idle-mcp")
        self.assertEqual(resp["result"]["serverInfo"]["version"], mcp.VERSION)

    def test_legacy_handle_message_still_works(self):
        resp = mcp.handle_message(
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
             "params": {"name": "ping", "arguments": {}}},
            lambda: mcp.BridgeClient("127.0.0.1", self.bridge.port, TOKEN, timeout=3))
        self.assertFalse(resp["result"]["isError"])

    def test_notification_gets_no_response(self):
        self.assertIsNone(self.server().handle_message(
            {"jsonrpc": "2.0", "method": "notifications/initialized"}))

    def test_unknown_method_is_error(self):
        resp = self.server().handle_message({"jsonrpc": "2.0", "id": 9, "method": "bogus/method"})
        self.assertEqual(resp["error"]["code"], -32601)

    def test_tools_list(self):
        resp = self.server().handle_message({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        names = [t["name"] for t in resp["result"]["tools"]]
        self.assertEqual(len(names), len(set(names)))
        for expected in ("ping", "screenshot", "tap", "idle_state", "advance_offline",
                         "find_nodes", "click", "type_text", "action", "wait_for", "ui_audit",
                         "game_state", "game_command", "engine_log", "screenshot_compare",
                         "launch_game", "stop_game", "game_output", "set_paused", "select_option"):
            self.assertIn(expected, names)
        for tool in resp["result"]["tools"]:
            self.assertIn("inputSchema", tool)
            self.assertEqual(tool["inputSchema"]["type"], "object")

    def test_ping_round_trip(self):
        result = self.call("ping")
        self.assertFalse(result["isError"])
        self.assertIn("pong", result["content"][0]["text"])

    def test_screenshot_returns_image_content_and_saves(self):
        result = self.call("screenshot", {"save_as": "first.png"})
        self.assertFalse(result["isError"])
        image = result["content"][0]
        self.assertEqual(image["type"], "image")
        self.assertEqual(image["mimeType"], "image/png")
        self.assertEqual(image["data"], FAKE_PNG)
        self.assertTrue(os.path.isfile(os.path.join(self.tmp, "artifacts", "first.png")))
        only_saved = self.call("screenshot", {"save_as": "second", "return_image": False})
        self.assertEqual([c["type"] for c in only_saved["content"]], ["text"])

    def test_screenshot_rejects_paths(self):
        before = len(self.bridge.requests)
        for bad in ("../x", "a/b", "/etc/passwd", ".hidden", "a\\b", "_x", "名字/x", "a b"):
            with self.subTest(name=bad):
                self.assertTrue(self.call("screenshot", {"save_as": bad})["isError"])
        self.assertEqual(len(self.bridge.requests), before)

    def test_screenshot_unicode_name(self):
        out = self.call("screenshot", {"save_as": "商店-購買_1"})
        self.assertFalse(out["isError"], out)
        self.assertTrue(os.path.isfile(os.path.join(self.tmp, "artifacts", "商店-購買_1.png")))

    def test_screenshot_scale_and_region_note(self):
        out = self.call("screenshot", {"region": [10, 20, 30, 40], "scale": 3})
        self.assertFalse(out["isError"], out)
        sent = self.bridge.requests[-1]["params"]
        self.assertEqual(sent["scale"], 3)
        self.assertIn("add (10, 20)", out["content"][-1]["text"])
        self.assertTrue(self.call("screenshot", {"scale": 9})["isError"])

    def test_tap_on_a_target_is_a_touch_click(self):
        self.assertFalse(self.call("tap", {"path": "hotspot:pause"})["isError"])
        sent = self.bridge.requests[-1]
        self.assertEqual(sent["method"], "click")
        self.assertEqual(sent["params"]["path"], "hotspot:pause")
        self.assertTrue(sent["params"]["touch"])
        self.assertFalse(self.call("tap", {"x": 5, "y": 6})["isError"])
        self.assertEqual(self.bridge.requests[-1]["method"], "tap")
        self.assertTrue(self.call("tap", {})["isError"])

    def test_select_option_validation(self):
        out = self.call("select_option", {"item": "好友"})
        self.assertFalse(out["isError"], out)
        self.assertEqual(self.bridge.requests[-1]["params"]["type"], "OptionButton")
        self.assertTrue(self.call("select_option", {"text_match": "x"})["isError"])
        ok = self.call("select_option", {"path": "/root/A", "item_index": 2})
        self.assertEqual(self.bridge.requests[-1]["params"]["item_index"], 2)
        self.assertFalse(ok["isError"])

    def test_screenshot_compare_flow(self):
        server = self.server()
        first = self.call("screenshot_compare", {"baseline": "base"}, server=server)
        self.assertIn("baseline_written", first["content"][-1]["text"])
        same = json.loads(self.call("screenshot_compare", {"baseline": "base"}, server=server)["content"][-1]["text"])
        self.assertTrue(same["passed"])
        self.assertEqual(same["changed_pixels"], 0)
        other = mcp.png_encode(2, 2, b"\xff\xff\xff\xff" + b"\x00\x00\x00\xff" * 3)
        with open(os.path.join(self.tmp, "artifacts", "other.png"), "wb") as fh:
            fh.write(other)
        diff = self.call("screenshot_compare", {"baseline": "base", "current": "other"}, server=server)
        self.assertEqual(diff["content"][0]["type"], "image")
        data = json.loads(diff["content"][-1]["text"])
        self.assertFalse(data["passed"])
        self.assertEqual(data["changed_pixels"], 1)
        self.assertEqual(data["changed_box"], [0, 0, 1, 1])

    def test_wrong_token(self):
        before = len(self.bridge.requests)
        result = self.call("ping", token="wrong")
        self.assertTrue(result["isError"])
        self.assertEqual(result["structuredContent"]["error"]["code"], "BRIDGE_UNVERIFIED")
        self.assertIn("GODOT_IDLE_MCP_TOKEN differs", result["content"][0]["text"])
        # only the hello went out: the wrong token itself never reached the port
        sent = self.bridge.requests[before:]
        self.assertEqual([r["method"] for r in sent], ["hello"])
        self.assertNotIn("token", sent[0])

    def test_token_only_after_hello(self):
        mcp._VERIFIED.clear()
        before = len(self.bridge.requests)
        server = self.server()
        self.assertFalse(self.call("ping", server=server)["isError"])
        self.assertFalse(self.call("ping", server=server)["isError"])
        sent = self.bridge.requests[before:]
        self.assertEqual([r["method"] for r in sent], ["hello", "ping", "ping"])
        self.assertNotIn("token", sent[0])
        self.assertTrue(32 <= len(sent[0]["nonce"]) <= 128)

    def test_impostor_on_port_gets_no_token(self):
        for name, reply in (
                ("wrong proof", lambda r: {"ok": True, "result": {"proof": "00" * 32}}),
                ("old bridge", lambda r: {"ok": False, "error": "Invalid token."}),
                ("garbage", lambda r: {"ok": True, "result": "hi"})):
            with self.subTest(listener=name):
                other = Listener(reply)
                other.start()
                try:
                    result = self.call("ping", port=other.port)
                finally:
                    other.stop()
                self.assertTrue(result["isError"])
                self.assertTrue(result["content"][0]["text"].startswith("BRIDGE_UNVERIFIED: "))
                self.assertEqual(len(other.requests), 1)
                self.assertNotIn("token", other.requests[0])

    def test_error_codes(self):
        result = self.call("game_state")
        self.assertTrue(result["content"][0]["text"].startswith("NOT_IMPLEMENTED: game state not implemented"))
        self.assertEqual(result["structuredContent"]["error"]["code"], "NOT_IMPLEMENTED")
        result = self.call("tap", {"x": -1, "y": 1})
        self.assertEqual(result["structuredContent"]["error"]["code"], "BAD_REQUEST")
        result = self.call("ping", port=1)
        error = result["structuredContent"]["error"]
        self.assertEqual(error["code"], "CONNECTION_FAILED")
        self.assertEqual(error["next"]["tool"], "launch_game")
        self.assertIn("Next: launch_game", result["content"][0]["text"])
        self.assertEqual(self.call("nope")["structuredContent"]["error"]["code"], "UNKNOWN_TOOL")
        # a bridge error without a code (older bridge) still comes through
        old = Listener(lambda r: ({"ok": True, "result": {"proof": hello_proof(TOKEN, r["nonce"])}}
                                  if r["method"] == "hello" else {"ok": False, "error": "something"}))
        old.start()
        try:
            result = self.call("ping", port=old.port)
        finally:
            old.stop()
        self.assertEqual(result["structuredContent"]["error"], {"code": "BRIDGE_ERROR", "message": "something"})
        for code in mcp.NEXT_TOOL:
            self.assertIn(code, mcp.ERROR_CODES)

    def test_missing_token_explains_setup(self):
        result = self.call("ping", token="")
        self.assertTrue(result["isError"])
        self.assertIn("GODOT_IDLE_MCP_TOKEN", result["content"][0]["text"])

    def test_bridge_not_connected_message(self):
        # Port 1 is reserved and refuses connections.
        result = self.call("ping", port=1)
        self.assertTrue(result["isError"])
        self.assertIn("debug build", result["content"][0]["text"])

    def test_unimplemented_state_passes_through(self):
        for tool in ("idle_state", "game_state"):
            result = self.call(tool)
            self.assertTrue(result["isError"])
            self.assertIn("not implemented", result["content"][0]["text"])
        self.assertEqual(self.bridge.requests[-1]["method"], "game_state")

    def test_parameter_validation(self):
        cases = [
            ("tap", {"x": -1, "y": 10}),
            ("tap", {"x": "left", "y": 10}),
            ("tap", {"x": 1, "y": 1, "button": 9}),
            ("swipe", {"x1": 0, "y1": 0, "x2": 1, "y2": 1, "duration_ms": 99999}),
            ("key", {"name": "f13"}),
            ("key", {"name": "a", "modifiers": ["hyper"]}),
            ("key", {"name": "中"}),
            ("key", {"name": "a", "hold_ms": 999999}),
            ("action", {}),
            ("type_text", {"text": "x" * 5000}),
            ("type_text", {}),
            ("click", {}),
            ("click", {"text_match": 5}),
            ("find_nodes", {"limit": 0}),
            ("wait_for", {}),
            ("wait_for", {"timeout_ms": 999999, "ms": 1}),
            ("wait_for", {"property": "visible", "equals": True}),
            ("wait_for", {"state_key": "gold"}),
            ("wait_for", {"text_match": "OK", "state": "shiny"}),
            ("set_time_scale", {"scale": 100}),
            ("set_time_scale", {"scale": 0}),
            ("set_paused", {}),
            ("advance_offline", {"seconds": 99999999}),
            ("scene_tree", {"max_depth": 99}),
            ("node_state", {"path": ""}),
            ("node_state", {"path": "/root/Main", "properties": ["x"] * 40}),
            ("game_command", {"name": "rm -rf /"}),
            ("game_command", {"name": "ok", "args": [1]}),
            ("engine_log", {"levels": ["fatal"]}),
            ("recent_logs", {"limit": 0}),
            ("screenshot", {"region": [0, 0, 0, 10]}),
            ("ping", {"instance": "Bad Name"}),
        ]
        before = len(self.bridge.requests)
        for name, args in cases:
            with self.subTest(tool=name, args=args):
                result = self.call(name, args)
                self.assertTrue(result["isError"], result)
        # Validation failures must never reach the bridge.
        self.assertEqual(len(self.bridge.requests), before)

    def test_valid_params_reach_bridge_cleaned(self):
        result = self.call("tap", {"x": 100, "y": 200, "extra": "dropped"})
        self.assertFalse(result["isError"])
        sent = self.bridge.requests[-1]
        self.assertEqual(sent["params"], {"x": 100.0, "y": 200.0, "button": 1,
                                          "double": False, "touch": False, "hold_ms": 0})
        self.call("click", {"text_match": "開始", "exact": True, "index": 1, "secret": 1})
        self.assertEqual(self.bridge.requests[-1]["params"],
                         {"text_match": "開始", "exact": True, "index": 1, "button": 1,
                          "double": False, "touch": False, "hold_ms": 0})
        self.call("wait_for", {"state_key": "screen", "equals": "town", "timeout_ms": 500})
        self.assertEqual(self.bridge.requests[-1]["params"],
                         {"state_key": "screen", "equals": "town", "timeout_ms": 500})
        self.call("type_text", {"text": "測試兔", "path": "/root/A/Name", "submit": True})
        self.assertEqual(self.bridge.requests[-1]["params"]["text"], "測試兔")

    def test_new_engine_errors_are_announced_once(self):
        server = self.server()
        self.bridge.errors_total = 0
        self.assertNotIn("engine error", self.call("ping", server=server)["content"][0]["text"])
        self.bridge.errors_total = 2
        text = self.call("ping", server=server)["content"][0]["text"]
        self.assertIn("2 new engine error", text)
        self.assertNotIn("engine error", self.call("ping", server=server)["content"][0]["text"])
        self.bridge.errors_total = 0

    def test_unknown_tool(self):
        result = self.call("eval_code", {"code": "OS.execute(...)"})
        self.assertTrue(result["isError"])
        self.assertIn("Unknown tool", result["content"][0]["text"])

    def test_instances_from_env(self):
        server = mcp.Server(env={"GODOT_IDLE_MCP_TOKEN": TOKEN,
                                 "GODOT_IDLE_MCP_INSTANCES": f"leader={self.bridge.port}, member=1"})
        ok = self.call("ping", {"instance": "leader"}, server=server)
        self.assertFalse(ok["isError"])
        self.assertTrue(self.call("ping", {"instance": "member"}, server=server)["isError"])
        unknown = self.call("ping", {"instance": "ghost"}, server=server)
        self.assertIn("Unknown instance", unknown["content"][0]["text"])

    def test_stdio_end_to_end(self):
        server_py = os.path.join(os.path.dirname(__file__), "..", "server",
                                 "godot_idle_mcp.py")
        env = dict(os.environ, GODOT_IDLE_MCP_TOKEN=TOKEN,
                   GODOT_IDLE_MCP_PORT=str(self.bridge.port))
        proc = subprocess.Popen(
            [sys.executable, server_py], stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, text=True, env=env)
        try:
            proc.stdin.write(json.dumps(
                {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                 "params": {"protocolVersion": "2025-03-26"}}) + "\n")
            proc.stdin.write(json.dumps(
                {"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
            proc.stdin.write(json.dumps(
                {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                 "params": {"name": "ping", "arguments": {}}}) + "\n")
            proc.stdin.flush()
            init = json.loads(proc.stdout.readline())
            self.assertEqual(init["result"]["protocolVersion"], "2025-03-26")
            # The notification must not produce a line; next line is id=2.
            call = json.loads(proc.stdout.readline())
            self.assertEqual(call["id"], 2)
            self.assertFalse(call["result"]["isError"])
        finally:
            proc.stdin.close()
            proc.stdout.close()
            proc.wait(timeout=5)


FAKE_GODOT = textwrap.dedent('''
    import json, os, socket, sys
    print("fake godot", " ".join(sys.argv[1:]), flush=True)
    if "--crash" in sys.argv:
        print("ERROR: boom", flush=True)
        sys.exit(3)
    if "--noise" in sys.argv:
        print("ALSA lib confmisc.c:855:(parse_card) cannot find card '0'", flush=True)
        print('ERROR: Condition "status < 0" is true. Returning: ERR_CANT_OPEN', flush=True)
        print("   at: init_output_device (drivers/alsa/audio_driver_alsa.cpp:97)", flush=True)
        print("WARNING: All audio drivers failed, falling back to the dummy driver.", flush=True)
        print("ERROR: real problem", flush=True)
    s = socket.socket()
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("127.0.0.1", int(os.environ["GODOT_IDLE_MCP_PORT"])))
    s.listen(5)
    print("[godot-idle-mcp] bridge listening", flush=True)
    while True:
        c, _ = s.accept()
        data = b""
        while b"\\n" not in data:
            data += c.recv(4096)
        req = json.loads(data.split(b"\\n")[0])
        if req["method"] == "hello":
            import hashlib, hmac
            proof = hmac.new(os.environ["GODOT_IDLE_MCP_TOKEN"].encode(),
                             ("godot-idle-mcp/bridge:" + req["nonce"]).encode(), hashlib.sha256).hexdigest()
            c.sendall((json.dumps({"ok": True, "result": {"proof": proof}}) + "\\n").encode())
            c.close()
            continue
        if req["method"] == "click":
            print("ERROR: Object freed while a signal is being emitted from it.", flush=True)
            print("   GDScript backtrace (most recent call first):", flush=True)
            print("       [0] _build_list (res://menu.gd:120)", flush=True)
            print("handle_crash: Program crashed with signal 11", flush=True)
            print("[1] 7fcb90245330 (libc.so.6+45330)", flush=True)
            c.close()
            os._exit(134)
        ok = req["token"] == os.environ["GODOT_IDLE_MCP_TOKEN"]
        c.sendall((json.dumps({"ok": ok, "result": {"godot_version": "fake", "method": req["method"]},
                              "error": "Invalid token.", "errors_total": 0}) + "\\n").encode())
        c.close()
''')


class LaunchTest(unittest.TestCase):
    """launch_game / game_output / stop_game with a fake Godot binary."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="godot-idle-mcp-launch-")
        project = os.path.join(self.tmp, "project")
        os.makedirs(project)
        open(os.path.join(project, "project.godot"), "w").close()
        fake = os.path.join(self.tmp, "fake_godot.py")
        with open(fake, "w") as fh:
            fh.write(FAKE_GODOT)
        self.server = mcp.Server(env={
            "GODOT_PROJECT": project,
            "GODOT_BIN": fake,
            "GODOT_IDLE_MCP_WRAPPER": f"{sys.executable} -I",
            "PATH": os.environ.get("PATH", ""),
            # Windows sockets need SYSTEMROOT in a child's environment (WinError 10106 without it)
            "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
            # a free port, so a game already running on the default one does not get in the way
            "GODOT_IDLE_MCP_PORT": str(mcp.Server._free_port()),
        })

    def tearDown(self):
        self.server.stop_all()

    def call(self, name, args=None):
        return self.server.call_tool(name, args or {})

    def test_launch_background_is_off_screen(self):
        out = self.call("launch_game", {"background": True, "wait_ready_ms": 10000})
        self.assertFalse(out["isError"], out)
        self.assertIn("--position -20000,-20000", json.loads(out["content"][0]["text"])["command"])
        plain = self.call("launch_game", {"wait_ready_ms": 10000})
        self.assertNotIn("--position", json.loads(plain["content"][0]["text"])["command"])

    def test_launch_talk_output_stop(self):
        out = self.call("launch_game", {"args": ["--server=http://127.0.0.1:1"], "resolution": "800x600",
                                        "clean_user_data": True, "wait_ready_ms": 10000})
        self.assertFalse(out["isError"], out)
        data = json.loads(out["content"][0]["text"])
        self.assertTrue(data["ready"])
        self.assertIn("-- --server=http://127.0.0.1:1", data["command"])
        self.assertIn("--resolution 800x600", data["command"])
        self.assertTrue(os.path.isdir(data["user_data"]))
        # the random token the server made reaches the game and is used for calls
        self.assertFalse(self.call("ping")["isError"])
        second = self.call("launch_game", {"instance": "member", "wait_ready_ms": 10000})
        self.assertFalse(second["isError"])
        self.assertNotEqual(json.loads(second["content"][0]["text"])["port"], data["port"])
        self.assertFalse(self.call("ping", {"instance": "member"})["isError"])
        lines = json.loads(self.call("game_output", {"contains": "fake godot"})["content"][0]["text"])
        self.assertEqual(len(lines["lines"]), 1)
        stopped = self.call("stop_game", {"instance": "member"})
        self.assertFalse(stopped["isError"])
        gone = self.call("game_output", {"instance": "member"})
        self.assertEqual(gone["structuredContent"]["error"]["code"], "INSTANCE_NOT_FOUND")

    def test_crash_before_ready_shows_output(self):
        out = self.call("launch_game", {"args": ["--crash"], "wait_ready_ms": 10000})
        self.assertTrue(out["isError"])
        self.assertIn("ERROR: boom", out["content"][0]["text"])

    def test_audio_noise_is_not_a_startup_error(self):
        out = self.call("launch_game", {"args": ["--noise"], "wait_ready_ms": 10000})
        data = json.loads(out["content"][0]["text"])
        self.assertEqual(data["startup_errors"], ["ERROR: real problem"])
        self.assertIn("audio driver", data["startup_noise_skipped"])

    def test_crash_during_a_call_is_reported(self):
        self.assertFalse(self.call("launch_game", {"wait_ready_ms": 10000})["isError"])
        out = self.call("click", {"text_match": "OK"})
        self.assertTrue(out["isError"])
        text = out["content"][0]["text"]
        self.assertIn("no longer running", text)
        self.assertIn("signal 11", text)
        self.assertIn("menu.gd:120", text)
        self.assertNotIn("libc.so.6", text)
        # later calls say the same instead of a bare connection error
        self.assertIn("no longer running", self.call("ping")["content"][0]["text"])

    def test_launch_with_another_program_on_the_port(self):
        other = Listener(lambda r: {"ok": True, "result": {"proof": "ab" * 32}})
        other.start()
        try:
            out = self.call("launch_game", {"port": other.port, "wait_ready_ms": 5000})
        finally:
            other.stop()
        self.assertTrue(out["isError"])
        self.assertIn(out["structuredContent"]["error"]["code"], ("BRIDGE_UNVERIFIED", "GAME_EXITED"))
        self.assertTrue(other.requests)
        for req in other.requests:
            self.assertNotIn("token", req)
        self.assertNotIn("default", self.server.games)

    def test_launch_validation(self):
        for args in ({"args": "--x"}, {"args": ["a"] * 40}, {"resolution": "big"},
                     {"port": 80}, {"instance": "../x"}):
            with self.subTest(args=args):
                self.assertTrue(self.call("launch_game", args)["isError"])

    def test_launch_needs_project(self):
        server = mcp.Server(env={})
        self.assertIn("GODOT_PROJECT", server.call_tool("launch_game", {})["content"][0]["text"])


def _chunk(kind, body):
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))


class PngTest(unittest.TestCase):
    def test_round_trip(self):
        pixels = bytes((x * 7 + y * 13) % 256 for y in range(5) for x in range(6 * 4))
        png = mcp.png_encode(6, 5, pixels)
        self.assertEqual(mcp.png_decode(png), (6, 5, bytearray(pixels)))

    def test_decodes_every_filter_rgb(self):
        # one row per PNG filter type, RGB without alpha, as other encoders write them
        row = bytes([1, 2, 3, 4, 5, 6, 7, 8, 9])
        raw = bytearray()
        prev = bytes(9)
        for ftype in range(5):
            raw.append(ftype)
            for x in range(9):
                a = row[x - 3] if x >= 3 else 0
                b = prev[x]
                c = prev[x - 3] if x >= 3 else 0
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                pred = [0, a, b, (a + b) >> 1,
                        a if pa <= pb and pa <= pc else (b if pb <= pc else c)][ftype]
                raw.append((row[x] - pred) & 255)
            prev = row
        png = (b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", struct.pack(">IIBBBBB", 3, 5, 8, 2, 0, 0, 0))
               + _chunk(b"IDAT", zlib.compress(bytes(raw))) + _chunk(b"IEND", b""))
        w, h, rgba = mcp.png_decode(png)
        self.assertEqual((w, h), (3, 5))
        expected = bytes([1, 2, 3, 255, 4, 5, 6, 255, 7, 8, 9, 255]) * 5
        self.assertEqual(bytes(rgba), expected)

    def test_compare_threshold_and_size(self):
        a = mcp.png_encode(2, 1, b"\x10\x10\x10\xff\x10\x10\x10\xff")
        b = mcp.png_encode(2, 1, b"\x14\x10\x10\xff\x90\x10\x10\xff")
        result = mcp.compare_images(a, b, threshold=16)
        self.assertEqual(result["changed_pixels"], 1)
        self.assertEqual(result["changed_box"], [1, 0, 1, 1])
        c = mcp.png_encode(1, 1, b"\x00\x00\x00\xff")
        self.assertFalse(mcp.compare_images(a, c, 16)["same_size"])

    def test_rejects_non_png(self):
        with self.assertRaises(mcp.ToolError):
            mcp.png_decode(b"GIF89a....")



class RunStepsTest(unittest.TestCase):
    """run_steps and playthrough files, with call_tool replaced by canned answers."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.server = mcp.Server(env={"GODOT_IDLE_MCP_ARTIFACTS": tmp.name, "PLAY_NAME": "兔", "SECRET_KEY": "k"})
        self.calls = []
        self.answers = {}
        real = self.server.call_tool

        def call_tool(name, arguments):
            if name == "run_steps":
                return real(name, arguments)
            self.calls.append((name, arguments))
            queue = self.answers.get(name)
            return queue.pop(0) if queue else mcp._tool_text("{}")

        self.server.call_tool = call_tool

    def run_steps(self, **arguments):
        return self.server.call_tool("run_steps", arguments)

    def names(self):
        return [name for name, _ in self.calls if name != "wait_for"]

    def test_runs_in_order_and_stops_at_the_first_failure(self):
        self.answers["key"] = [mcp._tool_error("UNKNOWN_INPUT", "no such key")]
        out = self.run_steps(steps=[{"tool": "ping"}, {"tool": "key", "args": {"name": "q"}}, {"tool": "ping"}])
        self.assertEqual(self.names(), ["ping", "key"])
        self.assertTrue(out["isError"])
        self.assertEqual(out["structuredContent"]["error"]["code"], "UNKNOWN_INPUT")
        self.assertIn("Step 2 (key) failed: no such key", out["content"][0]["text"])

    def test_waits_for_a_node_but_does_not_repeat_other_failures(self):
        missing = mcp._tool_error("NODE_NOT_FOUND", "nothing")
        self.answers["click"] = [missing, missing]
        self.assertFalse(self.run_steps(steps=[{"tool": "click", "args": {"text_match": "OK"}}])["isError"])
        self.assertEqual(self.names(), ["click"] * 3)
        self.calls.clear()
        self.answers["click"] = [mcp._tool_error("BRIDGE_TIMEOUT", "slow")] * 2
        self.assertTrue(self.run_steps(steps=[{"tool": "click", "args": {"text_match": "OK"}}])["isError"])
        self.assertEqual(self.names(), ["click"])

    def test_bad_steps_run_nothing(self):
        good = {"tool": "ping"}
        for steps in ([], "x", [good, {"tool": "nope"}], [good, {"tool": "run_steps"}], [good, {"tool": "ping", "args": 1}],
                      [good, {"tool": "ping", "arguments": {}}], [good, {"tool": ["ping"]}], [good, {"tool": {}}],
                      [good] * (mcp.MAX_STEPS + 1)):
            self.assertTrue(self.run_steps(steps=steps)["isError"], steps)
        self.assertTrue(self.run_steps()["isError"])
        self.assertTrue(self.run_steps(steps=[good], play="x")["isError"])
        self.assertEqual(self.calls, [])

    def test_failed_comparison_or_slow_frames_fail_the_step(self):
        for tool in ("screenshot_compare", "performance"):
            self.answers[tool] = [mcp._tool_text('{"passed":false}')]
            out = self.run_steps(steps=[{"tool": tool}])
            self.assertEqual(out["structuredContent"]["error"]["code"], "STEP_FAILED", tool)

    def test_only_play_variables_are_filled_in(self):
        steps = [{"tool": "type_text", "args": {"text": "${PLAY_NAME} ${SECRET_KEY} $PLAY_NAME"}}]
        self.assertFalse(self.run_steps(steps=steps, save_as="a")["isError"])
        self.assertEqual(self.calls[0][1]["text"], "兔 ${SECRET_KEY} $PLAY_NAME")
        self.assertEqual(mcp.load_play(self.server.play_path("a")), steps)
        out = self.run_steps(steps=[{"tool": "type_text", "args": {"text": "${PLAY_MISSING}"}}])
        self.assertIn("PLAY_MISSING", out["content"][0]["text"])

    def test_save_only_when_all_passed_and_warn_about_passwords(self):
        self.answers["key"] = [mcp._tool_error("UNKNOWN_INPUT", "x")]
        self.run_steps(steps=[{"tool": "key"}], save_as="bad")
        self.assertFalse(os.path.exists(self.server.play_path("bad")))
        self.answers["type_text"] = [mcp._tool_text(mcp._json({"typed": 3, "text_now": "•••"}))]
        out = json.loads(self.run_steps(steps=[{"tool": "type_text", "args": {"text": "abc"}}],
                                        save_as="login")["content"][0]["text"])
        self.assertIn("password", out["warning"])
        self.assertTrue(self.run_steps(play="../login")["isError"])
        self.assertFalse(self.run_steps(play="login")["isError"])

    def test_images_only_from_the_last_step(self):
        image = {"type": "image", "data": "eA==", "mimeType": "image/png"}
        shot = {"content": [image, {"type": "text", "text": "Screenshot"}], "isError": False}
        self.answers["screenshot"] = [shot, shot]
        out = self.run_steps(steps=[{"tool": "screenshot"}, {"tool": "screenshot"}])
        self.assertEqual([c["type"] for c in out["content"]], ["image", "text"])

    def test_play_files_exit_codes(self):
        import contextlib
        import io
        good, bad = self.server.play_path("good"), self.server.play_path("bad")
        self.run_steps(steps=[{"tool": "ping"}], save_as="good")
        with open(bad, "w", encoding="utf-8") as fh:
            fh.write('{"version": 2}')
        with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(mcp.play_files(self.server, [good]), 0)
            self.calls.clear()
            self.assertEqual(mcp.play_files(self.server, [good, bad]), 2)
            self.assertEqual(self.calls, [])
            self.answers["ping"] = [mcp._tool_error("CONNECTION_FAILED", "no game")]
            self.assertEqual(mcp.play_files(self.server, [good, good]), 1)
        self.assertIn("1 of 2 playthroughs passed", out.getvalue())


if __name__ == "__main__":
    unittest.main()
