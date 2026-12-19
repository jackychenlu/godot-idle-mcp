extends Node
## Example game-side interface for an online RPG / screen-based game.
##
## Register this script as an autoload (or put it in your main scene) so it
## is in the group "mcp_debug". It gives the agent:
##   - game_state / wait_for(state_key=...): a small summary of where the
##     game is (screen, account, open windows, gold...) so the agent can wait
##     for "screen == town" instead of sleeping and guessing.
##   - game_command: a few setup shortcuts YOU choose (open a window, run a
##     server action). Keep it short; anything not listed is refused.
##
## Replace App / Net / Windows below with your own nodes. Nothing here runs
## in a release build because the bridge never starts there, but keep cheats
## behind your own debug checks too.


func _ready() -> void:
	add_to_group("mcp_debug")


func _app() -> Node:
	return get_tree().current_scene


## Plain data only (numbers, strings, arrays, dictionaries).
func mcp_get_state() -> Dictionary:
	var app := _app()
	return {
		"screen": str(app.get("screen_name")) if app else "",  # e.g. title / chars / create / town / battle
		"logged_in": false,          # Net.has_session()
		"busy": false,               # a request in flight: wait for false before the next step
		"gold": 0,                   # Net.save.gold
		"char": {"name": "", "level": 0},
		"open_windows": [],          # Windows.open_wins.keys()
		"players_in_town": 0,        # other clients you can see (multi-instance tests)
	}


## Shown in game_info.game_commands so the agent knows what it may call.
func mcp_list_commands() -> Array:
	return [
		{"name": "open_window", "args": {"name": "status|item|skill|shop"}},
		{"name": "close_windows", "args": {}},
		{"name": "act", "args": {"op": "buyItem", "args": {"id": "potion", "n": 1}}},
	]


## May be a coroutine (await a server reply before returning). Return
## {"error": "..."} alone to report a failure to the agent.
func mcp_command(name: String, args: Dictionary) -> Variant:
	match name:
		"open_window":
			# Windows.open(str(args.get("name", "")))
			return {"opened": str(args.get("name", ""))}
		"close_windows":
			# Windows.close_all()
			return {"closed": true}
		"act":
			# var reply = await Net.act_and_wait(str(args.get("op", "")), args.get("args", {}))
			# return {"ok": reply.ok, "revision": Net.revision}
			await get_tree().process_frame
			return {"ok": true}
	return {"error": "unknown command '%s'" % name}


## Optional: clickables that are not Controls, so the agent can find and click
## them by their words. Rects are in viewport pixels. Typical cases: a tab row
## drawn in _draw(), NPCs or objects in the world (convert with the canvas
## transform).
func mcp_get_hotspots() -> Array:
	var out: Array = []
	# for t in Hud.tabs:  # [{key, rect: Rect2}] drawn by the HUD
	# 	var r: Rect2 = t.rect
	# 	out.append({"id": "tab_" + t.key, "kind": "tab", "text": t.label, "rect": [r.position.x, r.position.y, r.size.x, r.size.y]})
	# var xf := get_viewport().get_canvas_transform()
	# for npc in Town.npcs:
	# 	var p: Vector2 = xf * npc.position
	# 	out.append({"id": "npc_" + npc.id, "kind": "npc", "text": npc.name, "rect": [p.x - 30, p.y - 80, 60, 80]})
	return out
