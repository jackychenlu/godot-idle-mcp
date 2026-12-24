# Changelog

## Unreleased

- run_steps (28th tool): several tool calls in one go, stopping at the first
  failure. Steps that need a node wait for it; a new engine error, a changed
  screenshot or frames that are too slow fail the step. Steps that passed can
  be saved as a playthrough (`save_as`) and run again (`play`).
- `godot_idle_mcp.py --play FILE...` replays saved playthroughs without an
  agent, each in a fresh game, with an exit code for CI.
- performance (29th tool): FPS, frame-time percentiles, slow frames, draw
  calls and growth of nodes/objects/memory. Needs the updated addon; an older
  bridge answers UNKNOWN_METHOD.

- CI (#7): the server tests on Python 3.9 and 3.14, and the live tests in a
  real Godot whose download is checked against a pinned SHA-512.
- A playtest skill for agents (#6) in `skills/playtest/`.

## 0.4.0 — 2026-12-20

- Hello check before the token (#4): the server no longer sends the token to
  whatever answers on the bridge port. It first sends `hello` with a random
  nonce and no token; the bridge answers with
  HMAC-SHA256(token, "godot-idle-mcp/bridge:" + nonce). Only a listener that
  proves the token gets requests that carry it. While launch_game waits for a
  new game, its polls carry no token; if another program answers on the port,
  launch_game stops the game and fails with BRIDGE_UNVERIFIED. The check runs
  once per port and token and again after a connection fails.
- Error codes (#5): every error result starts with a fixed code
  (`NODE_NOT_FOUND: Node not found: ...`) and carries
  `structuredContent.error` = `{code, message, next}`, where `next` names the
  tool that usually helps. The codes are listed in the README. The message
  text is unchanged.
- **Compatibility:** update the addon and the server together. A 0.4.0 server
  refuses a bridge from 0.3.x (it cannot answer hello) with
  BRIDGE_UNVERIFIED and sends it no token. A 0.3.x server still works with a
  0.4.0 bridge; its errors then arrive without codes. A wrong
  GODOT_IDLE_MCP_TOKEN now shows as BRIDGE_UNVERIFIED (the check fails before
  any request), not "Invalid token".

## 0.3.1 — 2026-12-20

- Password fields (LineEdit.secret) never echo what was typed: find_nodes,
  type_text's text_now and snapshots show • per character.
- click (and tap on a target) scrolls the lists a control is in to bring it
  into view, instead of failing with "scroll its list first".
- tap on a target (path, text_match… or a hotspot) instead of x/y: a touch
  click on it, the same as click(..., touch=true).
- launch_game `background`: the window opens far off-screen so it does not
  cover the desktop; it still renders, so screenshots and input work.
  GODOT_IDLE_MCP_BACKGROUND=1 makes it the default.
- Windows: backslashes in GODOT_IDLE_MCP_WRAPPER / GODOT_IDLE_MCP_GODOT_ARGS
  paths are kept (they were read as shell escapes).

## 0.3.0 — 2026-12-19

Fixes and tools from play-testing a networked game client (many windows,
two clients at once, a phone portrait layout).

- A game that crashes during or between calls is reported as such: exit
  code, signal, and the script error with its GDScript backtrace (C++ frames
  left out), instead of "could not connect".
- launch_game no longer lists audio-driver noise (no sound card on CI or
  under xvfb) as startup errors; it says how many lines it skipped.
- select_option (27th tool): pick a dropdown entry by text or index.
- Hotspots: the game's mcp_debug node may list custom-drawn clickables
  (`mcp_get_hotspots()`: tab rows drawn in _draw, NPCs in the world);
  find_nodes, click and wait_for handle them like nodes (`hotspot:<id>`).
- click/type_text by text prefer the control whose whole text is the word,
  that can be clicked and is enabled, over a label or a disabled twin that
  merely contains it; clicking a node scrolled out of its list fails clearly.
- find_nodes marks nodes cut off by a scroll list (`clipped`) and names the
  texture of picture buttons.
- ui_audit: `text_overflow` (words wider than their own box, drawn past it)
  and `text_clipped` (words cut by a clipping parent such as a list); counts
  every line of multi-line labels.
- screenshot: `scale` 1-4 to zoom into small text; with a region the reply
  says which offset turns image x/y back into tap coordinates.
- save_as / baseline names may use letters in any script (中文檔名).

## 0.2.0 — 2026-12-19

Play-testing tools, checked in a real Godot 4.7.1 (fixture project and a
networked game client: login, menus, windows, gameplay, a 2x scaled phone
UI and two clients at once).

- New tools (26 in total): find_nodes, click, type_text, action, wait_for,
  ui_audit, game_state, game_command, set_paused, engine_log,
  screenshot_compare, launch_game, stop_game, game_output.
- find/click by visible text (button, label, placeholder, rich text, a text
  meta such as `mcp_text`, or the tooltip); click warns when another control
  is under the pointer and fails clearly when the node is hidden, disabled
  or off screen.
- type_text types any Unicode (Chinese names) into a picked or focused field.
- key: f1-f12, modifiers, hold; action: press an Input Map action for a time.
- wait_for: node visible/gone/enabled, property, scene, game state key
  (equals or changed), engine log line, frames or ms; real time, works while
  paused; up to 120 s.
- Engine errors/warnings/prints captured in game (Godot 4.5+ Logger) with the
  script line; every tool reply notes new engine errors since the last call.
- Screenshots are in viewport pixels (same as click coordinates) even when the
  game scales its content; region, max_width, save to an artifacts folder,
  baseline compare with a red diff image (stdlib PNG codec).
- launch_game starts the configured project with a fresh token, waits for the
  bridge, keeps console output, supports several named instances and an empty
  user:// folder per run; agent args only go after `--`.
- Game-side `mcp_debug` adds `mcp_list_commands()` and `mcp_command()`
  (coroutines allowed); `idle_state` is now an alias of `game_state(key)`.

Fixes found by running the bridge in a real engine for the first time:

- tap now moves the pointer first (so hover logic runs), sends one kind of
  event (a mouse click, or touch with `touch=true`) and reports which control
  was under the pointer.
- Input landed in the wrong place when the project scales its content
  (content_scale_factor / stretch): coordinates are now mapped to the window.
- The bridge stopped answering while the game was paused (process mode).
- Values such as StringName, NodePath, Rect2 and packed arrays now serialize
  as data instead of strings.

## 0.1.0 — 2026-12-17

Initial MVP.

- Python stdlib-only MCP server over stdio (initialize / tools/list / tools/call).
- Godot 4.7 debug-only bridge addon (autoload via editor plugin), localhost
  TCP, token authentication, no eval.
- 12 tools: ping, game_info, screenshot, tap, swipe, key, scene_tree,
  node_state, set_time_scale, idle_state, advance_offline, recent_logs.
- Game-side `mcp_debug` group interface for idle state / offline simulation.
- unittest suite with a mock bridge (14 tests).
