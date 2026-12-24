"""Live tests: the real bridge inside a real Godot, driven through the server.

Skipped unless GODOT_BIN points at a Godot 4.5+ editor/binary. Screenshots
need a renderer: on a machine without a display set
GODOT_IDLE_MCP_WRAPPER="xvfb-run -a -s '-screen 0 1280x800x24'" (and maybe
GODOT_IDLE_MCP_GODOT_ARGS="--rendering-driver opengl3").

    GODOT_BIN=/path/to/godot python3 -m unittest tests.test_godot_live -v
"""

import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "server"))
import godot_idle_mcp as mcp  # noqa: E402

GODOT = os.environ.get("GODOT_BIN", "")


@unittest.skipUnless(GODOT, "set GODOT_BIN to run the live Godot tests")
class LiveBridgeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="godot-idle-mcp-")
        project = os.path.join(cls.tmp, "project")
        shutil.copytree(os.path.join(HERE, "fixture_project"), project)
        shutil.copytree(os.path.join(HERE, "..", "addons", "godot_idle_mcp"),
                        os.path.join(project, "addons", "godot_idle_mcp"))
        subprocess.run([GODOT, "--headless", "--path", project, "--import"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=300, check=False)
        env = dict(os.environ, GODOT_PROJECT=project,
                   GODOT_IDLE_MCP_ARTIFACTS=os.path.join(cls.tmp, "artifacts"))
        env.pop("GODOT_IDLE_MCP_TOKEN", None)
        cls.server = mcp.Server(env=env)
        out = cls.server.call_tool("launch_game", {"wait_ready_ms": 60000, "background": True})
        if out["isError"]:
            raise RuntimeError(out["content"][0]["text"])

    @classmethod
    def tearDownClass(cls):
        cls.server.stop_all()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def call(self, name, args=None, ok=True):
        out = self.server.call_tool(name, args or {})
        if ok:
            self.assertFalse(out["isError"], out["content"][-1]["text"])
        return out

    def data(self, name, args=None, ok=True):
        text = self.call(name, args, ok)["content"][-1]["text"]
        return json.loads(text.split("\n\n⚠")[0]) if ok else text

    def setUp(self):
        self.call("game_command", {"name": "reset"})

    def test_find_and_click_by_text(self):
        found = self.data("find_nodes", {"text_match": "加一"})
        self.assertEqual(found["count"], 1)
        self.assertEqual(found["nodes"][0]["type"], "Button")
        clicked = self.data("click", {"text_match": "加一"})
        self.assertNotIn("warning", clicked)
        self.assertEqual(self.data("game_state", {"key": "clicks"})["value"], 1)

    def test_click_picture_button_by_meta(self):
        self.data("click", {"text_match": "背包", "exact": True})
        self.data("wait_for", {"text_match": "開背包", "timeout_ms": 2000})

    def test_click_warns_when_covered(self):
        clicked = self.data("click", {"text_match": "被蓋住"})
        self.assertIn("Cover", clicked.get("warning", ""))

    def test_click_offscreen_fails(self):
        text = self.data("click", {"text_match": "看不到"}, ok=False)
        self.assertIn("outside the viewport", text)

    def test_type_unicode_text(self):
        typed = self.data("type_text", {"text_match": "名字", "text": "測試兔", "clear": True})
        self.assertEqual(typed["text_now"], "測試兔")
        self.assertEqual(self.data("game_state", {"key": "name"})["value"], "測試兔")

    def test_secret_field_is_masked(self):
        typed = self.data("type_text", {"text_match": "密碼", "text": "hunter2", "clear": True})
        self.assertEqual(typed["text_now"], "•" * 7)
        found = self.data("find_nodes", {"name": "PasswordField"})
        self.assertNotIn("hunter2", json.dumps(found, ensure_ascii=False))

    def test_action_hold_moves(self):
        before = self.data("game_state", {"key": "walker.x"})["value"]
        self.data("action", {"name": "move_right", "hold_ms": 400})
        after = self.data("game_state", {"key": "walker.x"})["value"]
        self.assertGreater(after - before, 15)

    def test_wait_for_state_and_timeout(self):
        self.data("game_command", {"name": "add_clicks", "args": {"n": 3}})
        met = self.data("wait_for", {"state_key": "clicks", "equals": 3, "timeout_ms": 1000})
        self.assertTrue(met["met"])
        text = self.data("wait_for", {"state_key": "clicks", "equals": 99, "timeout_ms": 300}, ok=False)
        self.assertIn("Timed out", text)

    def test_pause_keeps_bridge_alive(self):
        self.data("key", {"name": "p"})
        self.data("wait_for", {"frames": 2})
        self.assertTrue(self.data("game_state", {"key": "paused"})["value"])
        self.data("set_paused", {"paused": False})
        self.assertFalse(self.data("game_state", {"key": "paused"})["value"])

    def test_engine_errors_are_reported(self):
        out = self.call("key", {"name": "e"})
        self.assertIn("new engine error", out["content"][-1]["text"])
        log = self.data("engine_log", {"levels": ["error"], "contains": "E pressed"})
        self.assertTrue(log["entries"])
        self.assertIn("main.gd", log["entries"][-1]["where"])

    def test_ui_audit(self):
        audit = self.data("ui_audit")
        kinds = {(i["kind"], i["path"].rsplit("/", 1)[-1]) for i in audit["issues"]}
        self.assertIn(("text_cut", "CutLabel"), kinds)
        self.assertIn(("offscreen", "Offscreen"), kinds)

    def test_select_option(self):
        out = self.data("select_option", {"item": "邀請"})
        self.assertEqual(out["selected"], "好友邀請")
        self.assertEqual(out["items"], ["好友", "好友邀請", "主城玩家"])
        self.assertEqual(self.data("game_state", {"key": "picked"})["value"], "好友邀請")
        self.assertIn("Entries", self.data("select_option", {"item": "沒有"}, ok=False))

    def test_click_prefers_the_button(self):
        clicked = self.data("click", {"text_match": "建立公會"})
        self.assertEqual(clicked["target"]["type"], "Button")
        self.data("wait_for", {"text_match": "建好了", "timeout_ms": 2000})

    def test_hotspots(self):
        found = self.data("find_nodes", {"text_match": "背包頁"})
        self.assertEqual(found["nodes"][0]["path"], "hotspot:tab_bag")
        self.data("click", {"path": "hotspot:tab_bag"})
        self.data("click", {"text_match": "背包頁"})
        self.assertEqual(self.data("game_state", {"key": "tab_hits"})["value"], 2)
        self.data("wait_for", {"path": "hotspot:tab_bag", "timeout_ms": 1000})

    def test_clipped_nodes_and_text(self):
        below = self.data("find_nodes", {"text_match": "在下面"})["nodes"][0]
        self.assertEqual(below.get("clipped"), "hidden")
        audit = self.data("ui_audit")
        kinds = {(i["kind"], i["path"].rsplit("/", 1)[-1]) for i in audit["issues"]}
        self.assertIn(("text_clipped", "LongLine"), kinds)
        # a click scrolls the list to it first
        self.data("click", {"text_match": "在下面"})
        self.data("wait_for", {"text_match": "按到清單下面", "timeout_ms": 2000})
        self.assertNotEqual(self.data("find_nodes", {"text_match": "在下面"})["nodes"][0].get("clipped"), "hidden")
        nested = self.data("find_nodes", {"text_match": "藏在面板下"})["nodes"][0]
        self.assertEqual(nested.get("clipped"), "hidden")
        # scrolling its own list does not bring it out from under the clipping panel
        self.assertIn("cut off", self.data("click", {"text_match": "藏在面板下"}, ok=False))

    def test_zoomed_region(self):
        out = self.call("screenshot", {"region": [400, 120, 140, 26], "scale": 3})
        png = base64.b64decode(out["content"][0]["data"])
        self.assertEqual(mcp.png_decode(png)[:2], (420, 78))

    def test_wait_timeout_is_not_a_crash(self):
        import time
        t0 = time.time()
        text = self.data("wait_for", {"text_match": "不存在的字", "timeout_ms": 300}, ok=False)
        self.assertIn("Timed out after 300 ms", text)
        self.assertNotIn("no longer running", text)
        self.assertLess(time.time() - t0, 1.5)

    def test_async_game_command(self):
        self.assertEqual(self.data("game_command", {"name": "slow"})["result"], {"done": True})
        self.assertIn("unknown command", self.data("game_command", {"name": "nope"}, ok=False))

    def test_screenshot_and_compare(self):
        out = self.call("screenshot", {"max_width": 320, "save_as": "shot"})
        self.assertEqual(out["content"][0]["type"], "image")
        png = base64.b64decode(out["content"][0]["data"])
        w, h, _ = mcp.png_decode(png)
        self.assertEqual((w, h), (320, 180))
        first = self.data("screenshot_compare", {"baseline": "home", "update_baseline": "always"})
        self.assertIn("baseline_written", first)
        same = self.data("screenshot_compare", {"baseline": "home"})
        self.assertTrue(same["passed"], same)
        self.data("type_text", {"text_match": "名字", "text": "變了", "clear": True})
        changed = self.call("screenshot_compare", {"baseline": "home"})
        result = json.loads(changed["content"][-1]["text"].split("\n\n⚠")[0])
        self.assertFalse(result["passed"])
        self.assertEqual(changed["content"][0]["type"], "image")

    def test_scaled_content_keeps_coordinates(self):
        # the game draws everything x2 (phone-style UI scaling): screenshots,
        # node rects and clicks must still agree with each other
        self.data("game_command", {"name": "zoom", "args": {"factor": 2.0}})
        try:
            info = self.data("game_info")
            self.assertEqual((info["viewport_width"], info["window_width"]), (320, 640))
            shot = self.call("screenshot")
            w, h, _ = mcp.png_decode(base64.b64decode(shot["content"][0]["data"]))
            self.assertEqual((w, h), (320, 180))
            button = self.data("find_nodes", {"text_match": "加一"})["nodes"][0]
            self.assertLess(button["center"][0], 320)
            clicked = self.data("click", {"text_match": "加一"})
            self.assertNotIn("warning", clicked)
            self.data("click", {"text_match": "加一", "touch": True})
            self.assertEqual(self.data("game_state", {"key": "clicks"})["value"], 2)
            full = self.call("screenshot", {"full_resolution": True})
            self.assertIn("2.0 image pixels per", full["content"][-1]["text"])
        finally:
            self.data("game_command", {"name": "zoom", "args": {"factor": 1.0}})

    def test_error_codes_from_the_bridge(self):
        cases = [("click", {"text_match": "沒有這個字"}, "NODE_NOT_FOUND"),
                 ("node_state", {"path": "/root/NoSuchNode"}, "NODE_NOT_FOUND"),
                 ("action", {"name": "no_such_action"}, "UNKNOWN_INPUT"),
                 ("wait_for", {"text_match": "永遠不會出現", "timeout_ms": 200}, "TIMEOUT")]
        for name, args, code in cases:
            with self.subTest(tool=name):
                out = self.call(name, args, ok=False)
                self.assertTrue(out["isError"])
                self.assertEqual(out["structuredContent"]["error"]["code"], code, out["content"][-1]["text"])

    def test_bridge_proves_the_token(self):
        game = self.server.games["default"]
        good = mcp.BridgeClient("127.0.0.1", game.port, game.token)
        good.verify()  # raises if the real bridge cannot prove the token
        with self.assertRaises(mcp.ToolError) as caught:
            mcp.BridgeClient("127.0.0.1", game.port, "not-the-token").verify()
        self.assertEqual(caught.exception.code, "BRIDGE_UNVERIFIED")
        bad_nonce = good._exchange({"method": "hello", "nonce": "xyz"}, None)
        self.assertFalse(bad_nonce["ok"])
        self.assertEqual(bad_nonce["code"], "BAD_REQUEST")

    def test_game_output_has_bridge_line(self):
        out = self.data("game_output", {"contains": "bridge listening"})
        self.assertTrue(out["lines"])

    def test_run_steps_and_replay_without_an_agent(self):
        steps = [
            {"tool": "game_command", "args": {"name": "reset"}},
            {"tool": "click", "args": {"text_match": "加一"}},
            {"tool": "wait_for", "args": {"state_key": "clicks", "equals": 1, "timeout_ms": 1000}},
            {"tool": "type_text", "args": {"name": "PasswordField", "text": "${PLAY_PASSWORD}", "clear": True}},
        ]
        self.server.env["PLAY_PASSWORD"] = "hunter2"
        out = self.data("run_steps", {"steps": steps, "save_as": "counter"})
        self.assertTrue(out["passed"], out)
        self.assertNotIn("warning", out)
        path = out["saved"]
        with open(path, encoding="utf-8") as fh:
            self.assertNotIn("hunter2", fh.read())
        self.assertTrue(self.data("run_steps", {"play": "counter"})["passed"])

        def replay(play):
            return subprocess.run(
                [sys.executable, os.path.join(HERE, "..", "server", "godot_idle_mcp.py"), "--play", play],
                env=dict(self.server.env, GODOT_IDLE_MCP_BACKGROUND="1"), stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, timeout=120)

        done = replay(path)
        self.assertEqual(done.returncode, 0, done.stdout.decode())
        broken = os.path.join(self.tmp, "broken.play.json")
        with open(broken, "w", encoding="utf-8") as fh:
            json.dump({"version": 1, "steps": steps[:2] + [
                {"tool": "wait_for", "args": {"state_key": "clicks", "equals": 2, "timeout_ms": 200}}]}, fh)
        done = replay(broken)
        self.assertEqual(done.returncode, 1, done.stdout.decode())
        self.assertIn("Timed out", done.stdout.decode())

    def test_run_steps_waits_for_a_node_and_stops_at_a_failure(self):
        out = self.call("run_steps", {"steps": [
            {"tool": "click", "args": {"text_match": "加一"}},
            {"tool": "click", "args": {"text_match": "沒有這個字"}},
            {"tool": "click", "args": {"text_match": "加一"}}], "step_timeout_ms": 400}, ok=False)
        self.assertTrue(out["isError"])
        self.assertEqual(out["structuredContent"]["error"]["code"], "NODE_NOT_FOUND")
        self.assertIn("Step 2 (click)", out["content"][-1]["text"])
        self.assertEqual(self.data("game_state", {"key": "clicks"})["value"], 1)

    def test_run_steps_fails_on_engine_errors(self):
        steps = [{"tool": "key", "args": {"name": "e"}}]
        out = self.call("run_steps", {"steps": steps}, ok=False)
        self.assertTrue(out["isError"])
        self.assertIn("E pressed", out["content"][-1]["text"])
        self.assertTrue(self.data("run_steps", {"steps": steps, "fail_on_engine_errors": False})["passed"])

    def test_performance(self):
        out = self.data("performance", {"ms": 500})
        self.assertGreater(out["frames"], 5)
        self.assertTrue(0.3 < out["seconds"] < 1.0, out)
        ms = out["frame_ms"]
        self.assertTrue(0 < ms["p50"] <= ms["p95"] <= ms["p99"] <= ms["max"], ms)
        self.assertGreater(out["now"]["nodes"], 10)
        self.assertIn("nodes", out["change"])
        # a freeze that already happened shows up when looking back
        self.data("game_command", {"name": "freeze", "args": {"ms": 200}})
        back = self.data("performance", {"ms": 2000, "wait": False, "max_p95_ms": 10000})
        self.assertGreaterEqual(back["frame_ms"]["max"], 190)
        self.assertGreaterEqual(back["slow_frames"], 1)
        self.assertTrue(back["passed"])
        slow = self.call("run_steps", {"steps": [
            {"tool": "performance", "args": {"ms": 200, "max_p95_ms": 0.1}}]}, ok=False)
        self.assertEqual(slow["structuredContent"]["error"]["code"], "STEP_FAILED")


if __name__ == "__main__":
    unittest.main()
