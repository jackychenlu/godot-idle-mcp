extends Node
## mcp_debug node for the fixture: state, commands.

func _ready() -> void:
	add_to_group("mcp_debug")


func mcp_get_state() -> Dictionary:
	var main := get_parent()
	return {"clicks": main.clicks, "name": main.name_field.text, "walker": {"x": main.walker.position.x},
		"paused": get_tree().paused}


func mcp_list_commands() -> Array:
	return [{"name": "reset", "args": {}}, {"name": "add_clicks", "args": {"n": "int"}}, {"name": "slow", "args": {}},
		{"name": "zoom", "args": {"factor": "float"}}]


func mcp_command(name: String, args: Dictionary) -> Variant:
	var main := get_parent()
	match name:
		"reset":
			main.clicks = 0
			main.name_field.text = ""
			main.status.text = "待命"
			return {"clicks": 0}
		"add_clicks":
			main.clicks += int(args.get("n", 1))
			return {"clicks": main.clicks}
		"zoom":
			get_tree().root.content_scale_factor = float(args.get("factor", 1.0))
			await get_tree().process_frame
			return {"factor": get_tree().root.content_scale_factor}
		"slow":
			await get_tree().create_timer(0.3).timeout
			return {"done": true}
	return {"error": "unknown command '%s'" % name}
