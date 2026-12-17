@tool
extends EditorPlugin
## Enabling this plugin registers the bridge as an autoload singleton.
## The bridge itself still refuses to start outside debug builds and
## without GODOT_IDLE_MCP_TOKEN, so leaving the plugin enabled is safe;
## remove the autoload before shipping if you prefer belt and braces.


func _enter_tree() -> void:
	add_autoload_singleton("GodotIdleMcpBridge", "res://addons/godot_idle_mcp/bridge.gd")


func _exit_tree() -> void:
	remove_autoload_singleton("GodotIdleMcpBridge")
