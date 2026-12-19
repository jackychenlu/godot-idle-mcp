extends Node
## Example game-side interface for godot-idle-mcp.
##
## Attach this script to any node in your main scene (or an autoload),
## add that node to the group "mcp_debug", and replace the placeholder
## values with your real game state. Only expose read/advance operations
## you are comfortable with in a debug build; never ship a release build
## with cheats reachable, even though the bridge itself is debug-only.


func _ready() -> void:
	add_to_group("mcp_debug")


## Called by the game_state / idle_state tools (and wait_for state_key). Return plain data only.
func mcp_get_state() -> Dictionary:
	return {
		"save_version": 3,
		"currencies": {"gold": 12345, "gems": 67},
		"income_per_second": 42.5,
		"prestige_count": 2,
		"offline_seconds_pending": 0,
	}


## Called by the advance_offline tool. Apply the same calculation your
## real offline-earnings code uses, then return a summary Dictionary.
func mcp_advance_offline(seconds: float) -> Dictionary:
	# TODO: replace with your real offline calculation, e.g.
	# var gained := Economy.apply_offline(seconds)
	# return {"gold_gained": gained}
	return {"advanced_seconds": seconds, "note": "placeholder; wire to your economy"}
