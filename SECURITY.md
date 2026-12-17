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
- **Read-mostly.** `node_state` only reads named properties. The mutating
  tools are input simulation, `Engine.time_scale`, and your own
  `mcp_advance_offline` implementation.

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
