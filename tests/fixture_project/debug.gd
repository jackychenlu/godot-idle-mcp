extends Node
## mcp_debug node for the fixture: state, commands.

func _ready() -> void:
	add_to_group("mcp_debug")


func mcp_get_state() -> Dictionary:
	var main := get_parent()
	return {"clicks": main.clicks, "name": main.name_field.text, "walker": {"x": main.walker.position.x},
		"paused": get_tree().paused, "picked": main.picked, "tab_hits": main.tab_hits}


func mcp_get_hotspots() -> Array:
	var r: Rect2 = get_parent().TAB
	return [{"id": "tab_bag", "kind": "tab", "text": "背包頁", "rect": [r.position.x, r.position.y, r.size.x, r.size.y]}]


func mcp_list_commands() -> Array:
	return [{"name": "reset", "args": {}}, {"name": "add_clicks", "args": {"n": "int"}}, {"name": "slow", "args": {}}, {"name": "freeze", "args": {"ms": "int"}},
		{"name": "zoom", "args": {"factor": "float"}}]


func mcp_command(name: String, args: Dictionary) -> Variant:
	var main := get_parent()
	match name:
		"reset":
			main.clicks = 0
			get_viewport().gui_release_focus()  # or the next key test types into a field
			main.name_field.text = ""
			main.find_child("PasswordField", true, false).text = ""
			main.status.text = "待命"
			main.tab_hits = 0
			return {"clicks": 0}
		"add_clicks":
			main.clicks += int(args.get("n", 1))
			return {"clicks": main.clicks}
		"zoom":
			get_tree().root.content_scale_factor = float(args.get("factor", 1.0))
			await get_tree().process_frame
			return {"factor": get_tree().root.content_scale_factor}
		"freeze":
			OS.delay_msec(int(args.get("ms", 100)))
			return {"done": true}
		"slow":
			await get_tree().create_timer(0.3).timeout
			return {"done": true}
	return {"error": "unknown command '%s'" % name}
