# Changelog

## 0.2.0 — 2026-12-19

Play-testing tools, checked in a real Godot 4.7.1 (fixture project and a
full online RPG client: login, character creation, town, windows, a fight,
a 2x scaled phone UI and two clients at once).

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
