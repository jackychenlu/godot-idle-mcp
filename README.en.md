<div align="center">

<h1>godot-idle-mcp 🎮🤖</h1>

<p align="center">
  <img src="https://img.shields.io/badge/godot-4.5%2B-478cbf?style=for-the-badge" alt="godot: 4.5+">
  <img src="https://img.shields.io/badge/python-3.9%2B-3776ab?style=for-the-badge" alt="python: 3.9+">
  <img src="https://img.shields.io/badge/tools-29-6f42c1?style=for-the-badge" alt="tools: 29">
  <img src="https://img.shields.io/badge/dependencies-none-2c7a4b?style=for-the-badge" alt="dependencies: none">
  <img src="https://img.shields.io/badge/license-MIT-30363d?style=for-the-badge" alt="license: MIT">
</p>

<h3>English | <a href="README.md">繁體中文</a></h3>

Let an AI agent <b>actually play your Godot game</b> to test it:<br>
look at the screen, click buttons by their text, type in any language, hold a direction to walk, and catch engine errors.

<br>

![A screenshot taken when an agent used these tools to start a small survivor game and reached the level-up screen](docs/images/playing.png)

</div>

It can also start and stop the game, open two clients at once to test multiplayer, compare screenshots, measure how smoothly the game runs, and save a playthrough as a test that runs again without an agent. The offline earnings simulation it was first made for, for idle games, is still here.

## Features 🎯

- [x] **Finds buttons by the text a player sees**, with no coordinates to write, in any language
- [x] **Waits for a condition before going on**, so nobody has to guess how long to sleep
- [x] **Knows as soon as the engine reports an error**: new errors are attached to the result of every step
- [x] **Checks the screen** for text that is cut off, buttons that are off-screen, and things covering each other
- [x] **Screenshot comparison and performance**: how much the picture changed, and how long each frame takes
- [x] **Saves playthroughs as tests** that run again in CI, without an agent
- [x] **Runs several games at once**, for parties and multiplayer
- [x] **Clear limits**: this machine only, debug builds only, and no running of arbitrary code

## What it sees 📺

This is the little game used for testing. `type_text` entered 小柴, and `click` pressed 加一 ("add one") twice. `ui_audit` points out the covered button on the right and the text that is cut off below:

![The test project: the text box holds 小柴, the counter is at 2, and there is a covered button on the right and text that is cut off](docs/images/fixture.png)

Both pictures were taken in Godot 4.7.1 with this tool's own `screenshot`.

## Requirements 📦

| You need | What for |
| :-- | :-- |
| Godot 4.5 or later | Running the game. 4.0–4.4 work too, but engine errors can't be captured. Tested with 4.7 |
| Python 3.9 or later | Running the MCP server. No `pip install` needed |
| Claude Code, Codex or another MCP client | The agent that plays the game. Not needed to run saved tests again |
| `xvfb` | Only on machines without a display |

## How it works 🧭

```mermaid
flowchart TD
    A["AI agent<br>Claude Code, Codex …"] <-->|"MCP over stdio"| S["server/godot_idle_mcp.py<br>Python standard library"]
    S -->|"launch_game<br>starts, stops, reads output"| G["Your game"]
    S <-->|"TCP 127.0.0.1<br>token authentication"| B["bridge.gd<br>autoload, debug builds only"]
    B --- G
    L["log_capture.gd<br>captures engine errors"] --- G
    L --> B
    D["mcp_debug<br>state and commands your<br>game provides (optional)"] --- G
    S --> F["artifacts folder<br>screenshots, test files"]
```

The bridge only runs on this machine, and only in debug builds. The server makes sure the other side knows the token before it sends the token.

## Installation 🚀

### 1. In Godot (once per game project)

1. Copy the whole `addons/godot_idle_mcp/` folder into your project's `addons/`.
2. In the Godot editor, go to Project → Project Settings → Plugins and enable **Godot Idle MCP Bridge**. This adds the bridge as an autoload (`GodotIdleMcpBridge`).
   - You can also do without the plugin: add `res://addons/godot_idle_mcp/bridge.gd` in the Autoload tab yourself, under any name.
3. Token:
   - If the MCP server starts the game for you with `launch_game`, you **don't need to set one**. The server makes a new one each time and passes it to the game.
   - If you start the game yourself (F5 in the editor), first set the environment variable `GODOT_IDLE_MCP_TOKEN=<a long random string>`, or the project setting `godot_idle_mcp/token`. **Never commit a real token to a public repo.**
4. Run the game in debug mode. It worked if the console prints `[godot-idle-mcp] bridge listening on 127.0.0.1:6510`. Without a token the bridge refuses to start, and it never starts in a release build.
5. (Optional) If an image button has no text, use `set_meta("mcp_text", "Backpack")` so that the agent can find it by text. Or list the meta names your project already uses in the project setting `godot_idle_mcp/text_metas` (for example `PackedStringArray("words")`). Buttons without text are also matched by `tooltip_text`.

To change the port, use the environment variable `GODOT_IDLE_MCP_PORT` or the project setting `godot_idle_mcp/port`.

### 2. In your MCP client

Claude Code (`.mcp.json` in the project root), with the server starting the game:

```json
{
  "mcpServers": {
    "godot": {
      "command": "python3",
      "args": ["/path/to/godot-idle-mcp/server/godot_idle_mcp.py"],
      "env": {
        "GODOT_BIN": "/path/to/Godot_v4.7.1-stable_linux.x86_64",
        "GODOT_PROJECT": "/path/to/your/game",
        "GODOT_IDLE_MCP_ARTIFACTS": "/path/to/your/game/.mcp-artifacts"
      }
    }
  }
}
```

On a machine without a display (CI, cloud), add `"GODOT_IDLE_MCP_WRAPPER": "xvfb-run -a -s '-screen 0 1920x1200x24'"`, and if needed `"GODOT_IDLE_MCP_GODOT_ARGS": "--rendering-driver opengl3"`.

If you start the game yourself, without launch_game, set `GODOT_IDLE_MCP_TOKEN` (the same as in the game) and `GODOT_IDLE_MCP_PORT` instead. For several clients you started yourself, use `GODOT_IDLE_MCP_INSTANCES="leader=6511,member=6512"`.

Codex (`~/.codex/config.toml`):

```toml
[mcp_servers.godot]
command = "python3"
args = ["/path/to/godot-idle-mcp/server/godot_idle_mcp.py"]
env = { GODOT_BIN = "/path/to/godot", GODOT_PROJECT = "/path/to/your/game" }
```

You need Python 3.9+ with nothing to pip install, and Godot 4.5+ (capturing engine errors uses the `Logger` added in 4.5; on 4.0–4.4 the other tools still work).

## Tools (29) 🧰

**Starting and stopping the game**

| Tool | What it does |
|---|---|
| `launch_game(args, instance, resolution, clean_user_data, headless, background)` | Opens `GODOT_PROJECT` with `GODOT_BIN` and returns once the bridge answers. `args` go after `--` (your game's own arguments, such as `--server=...`). `instance` lets you open several at once (for example leader / member to test a party). `clean_user_data` uses an empty `user://`, so no remembered account, settings or saves come along. `background` opens the window off-screen (it still draws, so screenshots and input work, and it doesn't cover the user's desktop; the environment variable `GODOT_IDLE_MCP_BACKGROUND=1` makes this the default) |
| `stop_game(instance)` | Closes it and returns its last output |
| `game_output(instance, contains, since_line)` | The game's console output, including errors at startup and the game's own prints |

**Looking**

| Tool | What it does |
|---|---|
| `game_info` | Version, scene, viewport and window size and scaling, FPS, paused or not, the control with focus or under the cursor, the project's Input Map actions, autoloads, and commands the game provides |
| `screenshot(region, max_width, save_as, full_resolution, scale)` | Takes a screenshot. **Image pixels = click coordinates**, even when the game is scaled (a 2x mobile layout, for example). When you crop with `region`, the reply says how much to add to the coordinates. `scale` enlarges 2 to 4 times (nearest neighbour) to read small text. `save_as` saves to the artifacts folder, and the file name can be in any language |
| `screenshot_compare(baseline, threshold, max_changed_ratio, update_baseline)` | Visual regression: compares with a baseline image, reports how much changed and where, and saves a diff image marked in red |
| `find_nodes(text_match, name, type, group, root, interactive_only)` | Finds nodes by the text a player sees (buttons, labels, placeholder text, tooltips), by name or by type, and returns the path, text, area and centre coordinates. It searches the whole tree, including UI in autoloads and hotspots your game declares (tabs you draw yourself, NPCs on a map; see `mcp_get_hotspots` below). Image buttons come with their texture's file name. Nodes cut off by a scrolling list are marked `clipped` |
| `scene_tree(root, visible_only)` / `node_state(path, properties)` | The scene tree and node properties (read-only) |
| `ui_audit(root)` | Checks for problems you can see: text cut off by its box (`text_cut`), text longer than its own box that is drawn outside it (`text_overflow`), text cut off by an outer list or panel (`text_clipped`), buttons or text boxes off-screen, buttons covering each other, and clickable controls of size 0 |
| `performance(ms, wait, max_p95_ms)` | How smoothly the game runs: FPS, time per frame (average / p50 / p95 / p99 / slowest), frames over twice as slow as the median, draw calls, and the number of nodes and objects, memory, and how much they grew meanwhile (to find leaks). It measures the next 3 seconds by default. `wait=false` looks at the time that just passed, for example after a battle. `max_p95_ms` also returns `passed`. With vsync or an FPS cap, time per frame can't go below the cap |
| `game_state(key)` | A state summary your game provides (`mcp_get_state()`). `key` picks one item, such as `char.level` |
| `engine_log(levels, contains, since_id)` | SCRIPT ERROR, push_error, push_warning and print captured in the game, with the script location |

**Acting**

| Tool | What it does |
|---|---|
| `click(text_match / path …)` | Finds something by text or path and clicks its centre with real mouse events. Hidden, disabled or off-screen targets give an error. If a different control is under the cursor at that point, you get a warning (covered, z-order or mouse_filter problems) |
| `tap(x, y)` / `swipe(...)` | Taps or drags by coordinates. `touch=true` sends touch events instead (mobile UI), and `hold_ms` is a long press |
| `select_option(item / item_index, text_match / path)` | Picks an item in a drop-down (OptionButton) and fires `item_selected`, as if a player chose it. The pop-up menu is a separate window where clicking by coordinates isn't reliable, so use this. Returns all the options |
| `type_text(text, text_match / path, clear, submit)` | Types any text (Chinese names too) into a given field or whatever has focus |
| `key(name, modifiers, hold_ms)` | Presses a key, with ctrl/shift/alt if you like, and can hold it |
| `action(name, hold_ms)` | Holds an action from the project's Input Map (for example `move_left` for 900 ms to walk). Code that polls `Input.is_action_pressed` sees it too |
| `wait_for(...)` | Waits for a condition before going on, so you don't have to guess how long to sleep: a node appears, disappears or can be pressed, a property equals a value or changes, the scene changes, an item in `game_state` equals a value or changes, some text appears in the engine log, or simply a number of frames or milliseconds. 120 seconds at most |
| `game_command(name, args)` | Runs a debug command your game offers (`mcp_command()`). The game decides which ones exist |
| `set_time_scale(scale)` / `set_paused(paused)` | Speeds up, slows down or pauses (the bridge still answers while paused) |
| `idle_state` / `advance_offline(seconds)` | For idle games: the state (same as `game_state`), and simulated offline earnings for up to 7 days |
| `run_steps(steps / play, save_as, …)` | Runs many steps in one go and stops at the first failure. See the next section |
| `ping` / `recent_logs` | Whether the bridge is alive, and the bridge's own event log |

If new engine errors appear in the game, the reply to that tool call ends with the line "⚠ N new engine error(s)". The agent knows it just broke something without having to check the console.

Left out on purpose: `call_method`, running arbitrary code, and reading or writing files in the game. An agent can do what is in these tables, plus whatever you wrote in your game's `mcp_debug` interface, so the limits are clear.

## Many steps in one go, saved as a test you can run again 🔁

`run_steps` runs a series of tool calls in one go, with less back and forth:

```json
{"steps": [
  {"tool": "click", "args": {"text_match": "Start game"}},
  {"tool": "type_text", "args": {"name": "PasswordField", "text": "${PLAY_PASSWORD}"}},
  {"tool": "wait_for", "args": {"state_key": "screen", "equals": "town"}},
  {"tool": "screenshot_compare", "args": {"baseline": "town"}}
], "save_as": "login"}
```

- Steps that need a node wait for it to appear, for up to `step_timeout_ms` (default 5000).
- A tool error, a `screenshot_compare` or `performance` that doesn't pass, or a new engine error in the game counts as a failure, and it stops at that step. If your game prints errors anyway, add `"fail_on_engine_errors": false`.
- It is only saved if everything passes, as `login.play.json` in the artifacts folder. Run it again with `run_steps(play="login")`.
- Write passwords as `${PLAY_NAME}`. They are read from environment variables at run time and never written to the file. Only variables starting with `PLAY_` are recognised, and no other environment variables can be read.

You can commit the saved file to your game project. After that it runs again without an agent, in CI too:

```bash
GODOT_BIN=/path/to/godot GODOT_PROJECT=/path/to/your/game PLAY_PASSWORD=... \
python3 server/godot_idle_mcp.py --play tests/login.play.json tests/shop.play.json
```

Each file starts a new game with an empty `user://` (if the file has its own `launch_game`, that is used), and the result of every step is printed. The exit code is `0` if everything passed, `1` if something failed, and `2` if a file couldn't be read. Baseline screenshots have to be in `GODOT_IDLE_MCP_ARTIFACTS` as well. Without a baseline, `screenshot_compare` saves the current picture as the baseline and passes. If you don't want that, add `"update_baseline": "never"` to the step.

## The interface in your game: mcp_debug 🔌

Put a node in an autoload or the main scene, add it to the group `mcp_debug`, and write the methods you need (all optional):

| Method | Which tool uses it |
|---|---|
| `mcp_get_state() -> Dictionary` | `game_state`, `idle_state`, `wait_for(state_key=...)` |
| `mcp_get_hotspots() -> Array` | Clickable things that aren't Controls: `[{text, rect: [x, y, w, h], id?, kind?}]` (viewport coordinates). `find_nodes`, `click` and `wait_for` treat them as nodes of `type: "Hotspot"` with the path `hotspot:<id>` |
| `mcp_list_commands() -> Array` | `game_info.game_commands` (so that the agent knows which commands exist) |
| `mcp_command(name, args) -> Variant` | `game_command`. It can be a coroutine (one that waits for a server before it returns). A return value of just `{"error": "..."}` counts as a failure |
| `mcp_advance_offline(seconds) -> Dictionary` | `advance_offline` |

Examples:

- `examples/rpg_mcp_debug_example.gd`: an online RPG built around screens. State has the current screen, login, open windows, gold and the number of players in the same town. Commands open windows and send actions to the server.
- `examples/mcp_debug_example.gd`: an idle game, with currency, income per second and offline earnings.

`mcp_get_state` is most useful when it holds the things an agent has to wait for, such as `screen`, `busy` (a request is under way) and `open_windows`. The agent can then write `wait_for(state_key="screen", equals="town")` instead of guessing how many seconds to wait.

## A typical session (what an agent does) 📋

```text
launch_game(args=["--server=http://127.0.0.1:8080"], resolution="1024x576", clean_user_data=true, background=true)
wait_for(text_match="Login", exact=true)
type_text(text_match="ID", text="tester01")
type_text(type="LineEdit", index=1, text="secret1")   # password fields (secret) are always reported as •
click(text_match="Register")
wait_for(state_key="screen", equals="chars", timeout_ms=30000)
click(text_match="New character")
click(text_match="Knight")                 # an image button, matched by its tooltip
type_text(text_match="Name", text="Tester")
click(text_match="OK", exact=true)
wait_for(state_key="screen", equals="town")
action(name="move_right", hold_ms=1200)
screenshot(save_as="town")                 # image pixels are click coordinates
ui_audit()                                 # text cut off, buttons off-screen, things covering each other
engine_log(levels=["error","script"])
launch_game(instance="member", ...)        # a second client to test multiplayer
```

## A skill for playtesting 🎓

[`skills/playtest/SKILL.md`](skills/playtest/SKILL.md) (written in Chinese) teaches an agent how to test a game with these tools: acting, waiting and asserting, treating every engine error as a failure, and being clear about what was really run. For Claude Code, copy the folder into your game project:

```bash
mkdir -p .claude/skills
cp -r /path/to/godot-idle-mcp/skills/playtest .claude/skills/godot-playtest
```

## Security 🔒

Localhost only, a token is required, the other side is verified before the token is sent (HMAC, see SECURITY.md), debug builds only, no eval, parameters checked on both sides, and limits on message size and connection time. `launch_game` only opens the `GODOT_BIN` and `GODOT_PROJECT` you configured, and any arguments an agent gives always go after `--`, where only the game reads them. Screenshots are only written to the artifacts folder, and file names can't contain a path. The threat model and rules for use are in [SECURITY.md](SECURITY.md). **Don't enable it in release builds, and don't open the port to the outside.**

## Error codes 🚦

When a tool fails, the reply starts with a fixed error code (for example `NODE_NOT_FOUND: Node not found: ...`), which is also in `structuredContent.error` as `{"code", "message", "next"}`. `next` is a tool that usually helps next (for example `find_nodes`), and is left out when there is none. An agent can branch on the code without parsing text.

| Code | Meaning |
|---|---|
| `BAD_REQUEST` | Wrong or out-of-range parameters (when the server's check fails, nothing is sent to the game) |
| `UNKNOWN_TOOL` / `UNKNOWN_METHOD` | There is no such tool / the bridge doesn't know this method |
| `NOT_CONFIGURED` | Something isn't set: the token or `GODOT_PROJECT`, or `GODOT_BIN` can't be started |
| `INSTANCE_NOT_FOUND` | There is no such instance |
| `FILE_NOT_FOUND` / `BAD_IMAGE` | The image isn't in artifacts / the image file can't be read |
| `CONNECTION_FAILED` | Can't connect to the bridge (the game isn't running, or the plugin isn't enabled) |
| `BRIDGE_TIMEOUT` | The bridge didn't answer in time (the game may be stuck) |
| `BRIDGE_UNVERIFIED` | The program on the port can't prove that it knows the token: the tokens differ, the bridge is older than 0.4.0, or another program has the port. The token was not sent |
| `AUTH_FAILED` | The bridge refused the token |
| `GAME_EXITED` | The game opened by `launch_game` has ended (with its exit code and last errors) |
| `NODE_NOT_FOUND` | The node, hotspot or root node wasn't found, or `index` is out of range |
| `ITEM_NOT_FOUND` | The drop-down has no such item |
| `WRONG_TYPE` | The node has the wrong type (not a Control or not an OptionButton, for example) |
| `NOT_VISIBLE` / `DISABLED` | Not visible / disabled |
| `OUT_OF_VIEW` | Off-screen, or cut off in a list that can't scroll to it |
| `NO_FOCUS` | No control has keyboard focus |
| `UNKNOWN_INPUT` | Unknown key, modifier or Input Map action |
| `TIMEOUT` | The condition in `wait_for` never came true |
| `STEP_FAILED` | A step in `run_steps` finished but the result was wrong: the picture differs, it was too slow, or an engine error appeared |
| `RENDER_FAILED` | The screenshot failed (no renderer) |
| `NOT_IMPLEMENTED` | The game doesn't have the matching `mcp_debug` method |
| `UNSUPPORTED` | This Godot version doesn't support it (the engine log needs 4.5+, for example) |
| `GAME_ERROR` | The game's own `mcp_debug` method reported an error or returned the wrong type |
| `BRIDGE_ERROR` | An error from an old bridge that has no error code |

## FAQ 🤔

### ❓ `CONNECTION_FAILED`: it can't connect to the game

The game isn't running, or the plugin isn't enabled. Look for `bridge listening on 127.0.0.1:6510` in the game's console. Without a token, the bridge doesn't start.

### ❓ `BRIDGE_UNVERIFIED`

The token in the game and the one in the server differ, or another program has taken the port. The easiest fix is to use `launch_game`, which makes the token for you.

### ❓ `find_nodes` can't find buttons I draw myself

Buttons drawn with `_draw` aren't nodes. Write `mcp_get_hotspots()`, or look at a screenshot and use `tap(x, y)`.

### ❓ Will it end up in the released game?

The bridge never starts in a release build. Even so, never commit a real token to a public repo.

## Limits ⚠️

- In UI you draw yourself (one control that draws a whole row of buttons with `_draw` and works out clicks in `gui_input`), `find_nodes` can't find the individual buttons. Write `mcp_get_hotspots()` in your `mcp_debug` node to list their text and areas, and the agent can click them by text. Otherwise you can only look at screenshots and use `tap(x, y)`.
- `wait_for(changed=true)` compares with the value at the moment of the call. If the action had already finished by then, use `equals` instead.
- The drag events in a swipe are synthetic. If your UI recognises gestures in `gui_input`, check that it behaves the same.
- Each call uses one TCP connection. That is simple, but not suited to frequent polling. To wait for something, use `wait_for`, which checks every frame inside the game.
- `set_time_scale` affects in-game time. For offline earnings calculated from real timestamps, use `advance_offline`.

## Development 🛠️

```bash
python3 -m unittest discover -s tests -v
```

- `tests/test_server.py`: the whole MCP flow with a mock bridge, parameter checks (nothing is sent to the game when a check fails), notices about new errors, several instances, `launch_game` / `game_output` / `stop_game` with a fake Godot, and decoding and comparing PNGs.
- `tests/test_godot_live.py`: **a real Godot**. It only runs when `GODOT_BIN` is set (without a display, add `GODOT_IDLE_MCP_WRAPPER` for xvfb). It opens the little game in `tests/fixture_project/` and tests clicking by text, image buttons, the warning about covered buttons, off-screen buttons, typing Chinese, holding an action to walk, wait conditions and timeouts, the bridge answering while paused, engine error notices and locations, the UI check, asynchronous game commands, screenshots and comparison, and coordinates that still match when the content is scaled 2x.

```bash
GODOT_BIN=/path/to/godot \
GODOT_IDLE_MCP_WRAPPER="xvfb-run -a -s '-screen 0 1280x800x24'" \
GODOT_IDLE_MCP_GODOT_ARGS="--rendering-driver opengl3" \
python3 -m unittest tests.test_godot_live -v
```

CI runs both sets on every push to `main` and on pull requests, the second with a pinned version of Godot. If any test is skipped, that counts as a failure.

## Version and license 📝

0.4.0, MIT License, see [LICENSE](LICENSE). Changes are listed in [CHANGELOG.md](CHANGELOG.md).
