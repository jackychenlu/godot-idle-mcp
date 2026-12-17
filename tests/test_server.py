"""Tests for the godot-idle-mcp server with a mock Godot bridge.

Run from the project root:  python3 -m unittest discover -s tests -v
"""

import base64
import json
import os
import socket
import subprocess
import sys
import threading
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "server"))
import godot_idle_mcp as mcp  # noqa: E402

TOKEN = "test-token-123"
FAKE_PNG = base64.b64encode(b"\x89PNG\r\n\x1a\nfake").decode()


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
                if req.get("token") != TOKEN:
                    resp = {"ok": False, "error": "Invalid token."}
                elif req["method"] == "ping":
                    resp = {"ok": True, "result": {"pong": True, "bridge_version": "0.1.0"}}
                elif req["method"] == "screenshot":
                    resp = {"ok": True, "result": {
                        "png_base64": FAKE_PNG, "width": 1080, "height": 1920}}
                elif req["method"] == "idle_state":
                    resp = {"ok": False, "error": "idle_state not implemented: ..."}
                else:
                    resp = {"ok": True, "result": {"method": req["method"],
                                                   "params": req["params"]}}
                conn.sendall((json.dumps(resp) + "\n").encode())

    def stop(self):
        self.sock.close()


class ServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bridge = MockBridge()
        cls.bridge.start()

    @classmethod
    def tearDownClass(cls):
        cls.bridge.stop()

    def factory(self, token=TOKEN, port=None):
        return lambda: mcp.BridgeClient("127.0.0.1", port or self.bridge.port, token, timeout=3)

    def call(self, name, arguments=None, **kw):
        resp = mcp.handle_message(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
             "params": {"name": name, "arguments": arguments or {}}},
            self.factory(**kw))
        return resp["result"]

    def test_initialize(self):
        resp = mcp.handle_message(
            {"jsonrpc": "2.0", "id": 0, "method": "initialize",
             "params": {"protocolVersion": "2024-11-05"}}, self.factory())
        self.assertEqual(resp["result"]["protocolVersion"], "2024-11-05")
        self.assertEqual(resp["result"]["serverInfo"]["name"], "godot-idle-mcp")

    def test_notification_gets_no_response(self):
        self.assertIsNone(mcp.handle_message(
            {"jsonrpc": "2.0", "method": "notifications/initialized"}, self.factory()))

    def test_unknown_method_is_error(self):
        resp = mcp.handle_message(
            {"jsonrpc": "2.0", "id": 9, "method": "bogus/method"}, self.factory())
        self.assertEqual(resp["error"]["code"], -32601)

    def test_tools_list(self):
        resp = mcp.handle_message(
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, self.factory())
        names = [t["name"] for t in resp["result"]["tools"]]
        self.assertEqual(len(names), 12)
        for expected in ("ping", "screenshot", "tap", "idle_state", "advance_offline"):
            self.assertIn(expected, names)
        for tool in resp["result"]["tools"]:
            self.assertIn("inputSchema", tool)

    def test_ping_round_trip(self):
        result = self.call("ping")
        self.assertFalse(result["isError"])
        self.assertIn("pong", result["content"][0]["text"])

    def test_screenshot_returns_image_content(self):
        result = self.call("screenshot")
        self.assertFalse(result["isError"])
        image = result["content"][0]
        self.assertEqual(image["type"], "image")
        self.assertEqual(image["mimeType"], "image/png")
        self.assertEqual(image["data"], FAKE_PNG)

    def test_wrong_token(self):
        result = self.call("ping", token="wrong")
        self.assertTrue(result["isError"])
        self.assertIn("Invalid token", result["content"][0]["text"])

    def test_missing_token_explains_setup(self):
        result = self.call("ping", token="")
        self.assertTrue(result["isError"])
        self.assertIn("GODOT_IDLE_MCP_TOKEN", result["content"][0]["text"])

    def test_bridge_not_connected_message(self):
        # Port 1 is reserved and refuses connections.
        result = self.call("ping", port=1)
        self.assertTrue(result["isError"])
        self.assertIn("debug build", result["content"][0]["text"])

    def test_unimplemented_idle_state_passes_through(self):
        result = self.call("idle_state")
        self.assertTrue(result["isError"])
        self.assertIn("not implemented", result["content"][0]["text"])

    def test_parameter_validation(self):
        cases = [
            ("tap", {"x": -1, "y": 10}),
            ("tap", {"x": "left", "y": 10}),
            ("swipe", {"x1": 0, "y1": 0, "x2": 1, "y2": 1, "duration_ms": 99999}),
            ("key", {"name": "f13"}),
            ("set_time_scale", {"scale": 100}),
            ("set_time_scale", {"scale": 0}),
            ("advance_offline", {"seconds": 99999999}),
            ("scene_tree", {"max_depth": 99}),
            ("node_state", {"path": ""}),
            ("node_state", {"path": "/root/Main", "properties": ["x"] * 40}),
            ("recent_logs", {"limit": 0}),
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
        self.assertEqual(sent["params"], {"x": 100.0, "y": 200.0})

    def test_unknown_tool(self):
        result = self.call("eval_code", {"code": "OS.execute(...)"})
        self.assertTrue(result["isError"])
        self.assertIn("Unknown tool", result["content"][0]["text"])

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


if __name__ == "__main__":
    unittest.main()
