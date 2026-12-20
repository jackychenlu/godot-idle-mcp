# Security / 安全說明

## Threat model

This tool lets an AI agent see and poke a running game: screenshots, taps,
scene inspection, time scaling, and (if the game implements it) offline
earnings simulation. That is effectively a cheat/debug console. It is
designed so that the only reachable surface is **your own machine, your own
debug build, with a secret token**.

## Protections

- **Debug builds only.** The bridge checks `OS.is_debug_build()` and does
  nothing in release builds, even if the addon is left in the project.
- **Localhost only.** The TCP server binds `127.0.0.1`. There is no option
  to bind another interface.
- **The token goes only to a listener that proves it.** Before the server
  sends the token to a port, it sends `hello` with a random 32-hex-character
  nonce and no token. The bridge answers with
  HMAC-SHA256(token, "godot-idle-mcp/bridge:" + nonce); the server compares
  it in constant time. A program that took the port first (before the game
  started listening, or after it exited) cannot answer, so it never receives
  the token; launch_game then stops the game and reports BRIDGE_UNVERIFIED.
  The check runs once per port and token, and again after any connection
  failure. Remaining gap: if the game exits and another program takes the
  port between two calls without a connection failure in between, the next
  call can still reach it. With launch_game the token is per launch, so it
  is then a spent token; a token you set yourself lives longer, so rotate it
  if that matters to you.
- **Token required.** Without `GODOT_IDLE_MCP_TOKEN` (env) or the
  `godot_idle_mcp/token` project setting, the bridge refuses to start.
  Tokens are compared in constant time. Use a long random value; do not
  commit a real token to a public repo (prefer the environment variable).
- **No eval.** There is no arbitrary code execution, no `call_method`, and
  no file access. The tool set is fixed; game-side hooks (`mcp_debug`)
  only run code you wrote.
- **Input validation on both sides.** Coordinate, duration, time-scale and
  offline-second ranges are checked in the Python server and again in the
  bridge. Requests are capped at 64 KiB, connections have a 10 s deadline,
  responses are capped at 16 MiB.
- **Read-mostly.** `node_state`, `find_nodes`, `scene_tree` and `ui_audit`
  only read. The mutating tools are input simulation (clicks, keys, input
  actions, typed text), `Engine.time_scale`, pausing the tree, and the
  game-side hooks you write yourself (`mcp_command`, `mcp_advance_offline`).
  `game_command` only forwards a name and JSON args to your `mcp_command`;
  refuse anything you did not list.
- **Launching is fixed by configuration.** `launch_game` runs only the
  `GODOT_BIN` and `GODOT_PROJECT` set in the MCP server's environment
  (optionally behind `GODOT_IDLE_MCP_WRAPPER`). Arguments from the agent are
  placed after `--`, where Godot hands them to the game as user arguments and
  does not read them itself (no `--script`, no other project). Each launch gets
  a fresh random token unless you set one.
- **Files stay in one folder.** Screenshots, baselines and diffs are written
  only inside `GODOT_IDLE_MCP_ARTIFACTS`; names are plain file names (no
  paths). The bridge itself still has no file access.
- **Engine log capture** keeps the last 500 engine messages in memory in the
  debug build. If your game prints secrets, the agent can read them.

## Rules for use

1. Never enable the bridge in a release/export build. The debug check is
   the safety net, not a license to ship it: remove the autoload/plugin
   before exporting if you can.
2. Never port-forward, tunnel, or proxy the bridge port off your machine.
   Anyone who can reach it with the token can drive your game.
3. Treat the token like a password. Rotate it if it leaks.
4. `mcp_advance_offline` and friends are cheats by design. Keep them
   behind your own debug flags too, so a stray release build cannot be
   abused even if the bridge were somehow started.

## Reporting

This is a personal open-source project. Open an issue in the repository
for security concerns; do not include real tokens in reports.
