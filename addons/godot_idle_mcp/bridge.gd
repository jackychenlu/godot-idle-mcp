extends Node
## godot-idle-mcp bridge (debug builds only).
##
## Listens on 127.0.0.1 for one newline-delimited JSON request per TCP
## connection: {"token": "...", "method": "...", "params": {...}}
## Responds with {"ok": true, "result": ...} or {"ok": false, "error": "..."}.
##
## Safety: refuses to start in non-debug builds, refuses to start without a
## token, binds localhost only, no eval / arbitrary code execution, request
## size cap, per-connection deadline. See SECURITY.md.
##
## Token: environment variable GODOT_IDLE_MCP_TOKEN, or project setting
## godot_idle_mcp/token. Port: GODOT_IDLE_MCP_PORT or godot_idle_mcp/port
## (default 6510).

const BRIDGE_VERSION := "0.1.0"
const MAX_REQUEST_BYTES := 65536
const CONNECTION_DEADLINE_MS := 10000
const MAX_LOG_ENTRIES := 200
const MAX_OFFLINE_SECONDS := 604800.0

var _server := TCPServer.new()
var _token := ""
var _peers: Array = []  # Array of {peer: StreamPeerTCP, buffer: PackedByteArray, deadline: int}
var _logs: Array[String] = []
var _tree_count := 0


func _ready() -> void:
	if not OS.is_debug_build():
		return
	_token = OS.get_environment("GODOT_IDLE_MCP_TOKEN")
	if _token.is_empty():
		_token = str(ProjectSettings.get_setting("godot_idle_mcp/token", ""))
	if _token.is_empty():
		push_warning("[godot-idle-mcp] GODOT_IDLE_MCP_TOKEN not set; bridge NOT started.")
		return
	var port := 6510
	var env_port := OS.get_environment("GODOT_IDLE_MCP_PORT")
	if not env_port.is_empty():
		port = int(env_port)
	else:
		port = int(ProjectSettings.get_setting("godot_idle_mcp/port", 6510))
	var err := _server.listen(port, "127.0.0.1")
	if err != OK:
		push_warning("[godot-idle-mcp] Failed to listen on 127.0.0.1:%d (error %d)." % [port, err])
		return
	_log("bridge listening on 127.0.0.1:%d" % port)
	print("[godot-idle-mcp] bridge listening on 127.0.0.1:%d (debug only)" % port)


func _process(_delta: float) -> void:
	if not _server.is_listening():
		return
	while _server.is_connection_available():
		var peer := _server.take_connection()
		if peer:
			_peers.append({
				"peer": peer,
				"buffer": PackedByteArray(),
				"deadline": Time.get_ticks_msec() + CONNECTION_DEADLINE_MS,
			})
	var now := Time.get_ticks_msec()
	for i in range(_peers.size() - 1, -1, -1):
		var entry: Dictionary = _peers[i]
		var peer: StreamPeerTCP = entry["peer"]
		peer.poll()
		if peer.get_status() != StreamPeerTCP.STATUS_CONNECTED or now > int(entry["deadline"]):
			peer.disconnect_from_host()
			_peers.remove_at(i)
			continue
		var available := peer.get_available_bytes()
		if available > 0:
			var data := peer.get_data(mini(available, MAX_REQUEST_BYTES + 1))
			if data[0] == OK:
				var buffer: PackedByteArray = entry["buffer"]
				buffer.append_array(data[1])
				entry["buffer"] = buffer
				if buffer.size() > MAX_REQUEST_BYTES:
					_respond(peer, {"ok": false, "error": "Request too large."})
					_peers.remove_at(i)
					continue
				var newline := buffer.find(10)  # '\n'
				if newline >= 0:
					var line := buffer.slice(0, newline).get_string_from_utf8()
					_peers.remove_at(i)
					_handle_request(peer, line)


func _handle_request(peer: StreamPeerTCP, line: String) -> void:
	var parsed: Variant = JSON.parse_string(line)
	if typeof(parsed) != TYPE_DICTIONARY:
		_respond(peer, {"ok": false, "error": "Request must be a JSON object."})
		return
	var request: Dictionary = parsed
	if not _constant_time_equals(str(request.get("token", "")), _token):
		_log("rejected request with bad token")
		_respond(peer, {"ok": false, "error": "Invalid token. Check GODOT_IDLE_MCP_TOKEN matches on both sides."})
		return
	var method := str(request.get("method", ""))
	var params: Dictionary = request.get("params", {}) if typeof(request.get("params", {})) == TYPE_DICTIONARY else {}
	_log("tool call: " + method)
	var outcome: Dictionary = await _dispatch(method, params)
	_respond(peer, outcome)


func _respond(peer: StreamPeerTCP, payload: Dictionary) -> void:
	peer.poll()
	if peer.get_status() == StreamPeerTCP.STATUS_CONNECTED:
		peer.put_data((JSON.stringify(payload) + "\n").to_utf8_buffer())
	peer.disconnect_from_host()


func _constant_time_equals(a: String, b: String) -> bool:
	var ab := a.to_utf8_buffer()
	var bb := b.to_utf8_buffer()
	var diff := ab.size() ^ bb.size()
	var n := maxi(ab.size(), bb.size())
	for i in n:
		var x := ab[i] if i < ab.size() else 0
		var y := bb[i] if i < bb.size() else 0
		diff |= x ^ y
	return diff == 0


func _log(message: String) -> void:
	_logs.append("[%s] %s" % [Time.get_time_string_from_system(), message])
	while _logs.size() > MAX_LOG_ENTRIES:
		_logs.pop_front()


## Games may call this to add their own entries to recent_logs.
func log_event(message: String) -> void:
	_log(message)


func _ok(result: Variant) -> Dictionary:
	return {"ok": true, "result": result}


func _fail(message: String) -> Dictionary:
	_log("error: " + message)
	return {"ok": false, "error": message}


func _dispatch(method: String, params: Dictionary) -> Dictionary:
	match method:
		"ping":
			return _ok({"pong": true, "bridge_version": BRIDGE_VERSION})
		"game_info":
			return _ok(_game_info())
		"screenshot":
			return await _screenshot()
		"tap":
			return _tap(Vector2(float(params.get("x", 0)), float(params.get("y", 0))))
		"swipe":
			return await _swipe(params)
		"key":
			return _key(str(params.get("name", "")))
		"scene_tree":
			return _ok(_scene_tree(int(params.get("max_depth", 6)), int(params.get("max_nodes", 300))))
		"node_state":
			return _node_state(str(params.get("path", "")), params.get("properties", []))
		"set_time_scale":
			var scale := float(params.get("scale", 1.0))
			if scale < 0.05 or scale > 20.0:
				return _fail("scale out of range [0.05, 20].")
			Engine.time_scale = scale
			return _ok({"time_scale": Engine.time_scale})
		"idle_state":
			return _idle_state()
		"advance_offline":
			return _advance_offline(float(params.get("seconds", 0)))
		"recent_logs":
			var limit := clampi(int(params.get("limit", 50)), 1, MAX_LOG_ENTRIES)
			return _ok({"logs": _logs.slice(maxi(0, _logs.size() - limit))})
		_:
			return _fail("Unknown method '%s'." % method)


func _game_info() -> Dictionary:
	var scene := get_tree().current_scene
	var viewport_size := get_viewport().get_visible_rect().size
	return {
		"godot_version": Engine.get_version_info().get("string", ""),
		"current_scene": scene.scene_file_path if scene else "",
		"viewport_width": int(viewport_size.x),
		"viewport_height": int(viewport_size.y),
		"fps": Engine.get_frames_per_second(),
		"os": OS.get_name(),
		"debug_build": OS.is_debug_build(),
		"time_scale": Engine.time_scale,
		"bridge_version": BRIDGE_VERSION,
	}


func _screenshot() -> Dictionary:
	await RenderingServer.frame_post_draw
	var image := get_viewport().get_texture().get_image()
	if image == null or image.is_empty():
		return _fail("Screenshot failed: viewport image is empty (headless display?).")
	var png := image.save_png_to_buffer()
	if png.is_empty():
		return _fail("Screenshot failed: PNG encoding returned no data.")
	return _ok({
		"png_base64": Marshalls.raw_to_base64(png),
		"width": image.get_width(),
		"height": image.get_height(),
	})


func _tap(pos: Vector2) -> Dictionary:
	var touch := InputEventScreenTouch.new()
	touch.index = 0
	touch.position = pos
	touch.pressed = true
	Input.parse_input_event(touch)
	var click := InputEventMouseButton.new()
	click.button_index = MOUSE_BUTTON_LEFT
	click.position = pos
	click.pressed = true
	Input.parse_input_event(click)
	touch = InputEventScreenTouch.new()
	touch.index = 0
	touch.position = pos
	touch.pressed = false
	Input.parse_input_event(touch)
	click = InputEventMouseButton.new()
	click.button_index = MOUSE_BUTTON_LEFT
	click.position = pos
	click.pressed = false
	Input.parse_input_event(click)
	return _ok({"tapped": [pos.x, pos.y]})


func _swipe(params: Dictionary) -> Dictionary:
	var from := Vector2(float(params.get("x1", 0)), float(params.get("y1", 0)))
	var to := Vector2(float(params.get("x2", 0)), float(params.get("y2", 0)))
	var duration_ms := clampi(int(params.get("duration_ms", 300)), 0, 5000)
	var press := InputEventScreenTouch.new()
	press.index = 0
	press.position = from
	press.pressed = true
	Input.parse_input_event(press)
	var steps := maxi(1, duration_ms / 16)
	var previous := from
	for i in range(1, steps + 1):
		var pos := from.lerp(to, float(i) / float(steps))
		var drag := InputEventScreenDrag.new()
		drag.index = 0
		drag.position = pos
		drag.relative = pos - previous
		Input.parse_input_event(drag)
		previous = pos
		if duration_ms > 0:
			await get_tree().create_timer(float(duration_ms) / 1000.0 / float(steps), true, false, true).timeout
	var release := InputEventScreenTouch.new()
	release.index = 0
	release.position = to
	release.pressed = false
	Input.parse_input_event(release)
	return _ok({"swiped_from": [from.x, from.y], "swiped_to": [to.x, to.y], "duration_ms": duration_ms})


func _key(name: String) -> Dictionary:
	var keycode := KEY_NONE
	match name:
		"enter": keycode = KEY_ENTER
		"escape": keycode = KEY_ESCAPE
		"space": keycode = KEY_SPACE
		"tab": keycode = KEY_TAB
		"backspace": keycode = KEY_BACKSPACE
		"delete": keycode = KEY_DELETE
		"up": keycode = KEY_UP
		"down": keycode = KEY_DOWN
		"left": keycode = KEY_LEFT
		"right": keycode = KEY_RIGHT
		"home": keycode = KEY_HOME
		"end": keycode = KEY_END
		"pageup": keycode = KEY_PAGEUP
		"pagedown": keycode = KEY_PAGEDOWN
		_:
			if name.length() == 1:
				keycode = OS.find_keycode_from_string(name.to_upper())
	if keycode == KEY_NONE:
		return _fail("Unknown key '%s'." % name)
	for pressed in [true, false]:
		var event := InputEventKey.new()
		event.keycode = keycode
		event.physical_keycode = keycode
		event.pressed = pressed
		Input.parse_input_event(event)
	return _ok({"key": name})


func _scene_tree(max_depth: int, max_nodes: int) -> Dictionary:
	_tree_count = 0
	var root_node: Node = get_tree().current_scene
	if root_node == null:
		root_node = get_tree().root
	return {
		"tree": _tree_node(root_node, 0, clampi(max_depth, 1, 12), clampi(max_nodes, 1, 2000)),
		"node_count": _tree_count,
		"truncated": _tree_count >= max_nodes,
	}


func _tree_node(node: Node, depth: int, max_depth: int, max_nodes: int) -> Dictionary:
	_tree_count += 1
	var entry := {
		"name": node.name,
		"type": node.get_class(),
		"path": str(node.get_path()),
	}
	if depth < max_depth and _tree_count < max_nodes:
		var children: Array = []
		for child in node.get_children():
			if _tree_count >= max_nodes:
				break
			children.append(_tree_node(child, depth + 1, max_depth, max_nodes))
		if not children.is_empty():
			entry["children"] = children
	return entry


func _node_state(path: String, properties: Variant) -> Dictionary:
	var node := get_node_or_null(path)
	if node == null and get_tree().current_scene:
		node = get_tree().current_scene.get_node_or_null(path)
	if node == null:
		return _fail("Node not found: '%s'. Use scene_tree to see valid paths." % path)
	var result := {
		"path": str(node.get_path()),
		"name": node.name,
		"type": node.get_class(),
		"properties": {},
	}
	if typeof(properties) == TYPE_ARRAY:
		for prop in properties:
			var prop_name := str(prop)
			# get() on a missing property errors in debug; check the list first.
			var exists := false
			for info in node.get_property_list():
				if str(info.get("name", "")) == prop_name:
					exists = true
					break
			result["properties"][prop_name] = _serialize(node.get(prop_name), 0) if exists else "<no such property>"
	return _ok(result)


func _debug_node() -> Node:
	return get_tree().get_first_node_in_group("mcp_debug")


func _idle_state() -> Dictionary:
	var node := _debug_node()
	if node == null or not node.has_method("mcp_get_state"):
		return _fail("idle_state not implemented: add a node to group 'mcp_debug' with func mcp_get_state() -> Dictionary. See README example.")
	var state: Variant = node.call("mcp_get_state")
	if typeof(state) != TYPE_DICTIONARY:
		return _fail("mcp_get_state() must return a Dictionary, got %s." % type_string(typeof(state)))
	return _ok(_serialize(state, 0))


func _advance_offline(seconds: float) -> Dictionary:
	if seconds < 0.0 or seconds > MAX_OFFLINE_SECONDS:
		return _fail("seconds out of range [0, 604800] (max 7 days).")
	var node := _debug_node()
	if node == null or not node.has_method("mcp_advance_offline"):
		return _fail("advance_offline not implemented: add func mcp_advance_offline(seconds: float) to the 'mcp_debug' node. See README example.")
	var outcome: Variant = node.call("mcp_advance_offline", seconds)
	return _ok({"advanced_seconds": seconds, "result": _serialize(outcome, 0)})


## Convert a Variant into JSON-safe data with depth/size caps.
func _serialize(value: Variant, depth: int) -> Variant:
	if depth > 6:
		return "<max depth>"
	match typeof(value):
		TYPE_NIL, TYPE_BOOL, TYPE_INT, TYPE_FLOAT, TYPE_STRING:
			return value
		TYPE_VECTOR2:
			return [value.x, value.y]
		TYPE_VECTOR2I:
			return [value.x, value.y]
		TYPE_VECTOR3:
			return [value.x, value.y, value.z]
		TYPE_COLOR:
			return [value.r, value.g, value.b, value.a]
		TYPE_ARRAY:
			var out: Array = []
			for i in mini(value.size(), 100):
				out.append(_serialize(value[i], depth + 1))
			return out
		TYPE_DICTIONARY:
			var out := {}
			var count := 0
			for key in value.keys():
				if count >= 100:
					break
				out[str(key)] = _serialize(value[key], depth + 1)
				count += 1
			return out
		TYPE_OBJECT:
			if value == null:
				return null
			return "<%s>" % value.get_class()
		_:
			return str(value)
