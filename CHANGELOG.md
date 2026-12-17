# Changelog

## 0.1.0 — 2026-12-17

Initial MVP.

- Python stdlib-only MCP server over stdio (initialize / tools/list / tools/call).
- Godot 4.7 debug-only bridge addon (autoload via editor plugin), localhost
  TCP, token authentication, no eval.
- 12 tools: ping, game_info, screenshot, tap, swipe, key, scene_tree,
  node_state, set_time_scale, idle_state, advance_offline, recent_logs.
- Game-side `mcp_debug` group interface for idle state / offline simulation.
- unittest suite with a mock bridge (14 tests).
