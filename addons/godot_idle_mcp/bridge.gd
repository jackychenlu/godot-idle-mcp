extends Node
## godot-idle-mcp bridge (debug builds only).
##
## Listens on 127.0.0.1 for one newline-delimited JSON request per TCP
## connection: {"token": "...", "method": "...", "params": {...}}
## Responds with {"ok": true, "result": ..., "errors_total": n} or
## {"ok": false, "error": "...", "code": "NODE_NOT_FOUND", "errors_total": n}.
## errors_total is the number of engine errors captured so far, so the server
## can tell the agent when a tool call caused new SCRIPT ERRORs. code is one
## of the fixed error codes listed in the README.
##
## Handshake: before the server sends the token to a port it first sends
## {"method": "hello", "nonce": "<hex>"} with no token. The bridge answers with
## HMAC-SHA256(token, "godot-idle-mcp/bridge:" + nonce), which proves it knows
## the token without revealing it, so a program that grabbed the port first
## never receives the token.
##
## Safety: refuses to start in non-debug builds, refuses to start without a
## token, binds localhost only, no eval / arbitrary code execution, request
## size cap, per-connection read deadline. See SECURITY.md.
##
## Token: environment variable GODOT_IDLE_MCP_TOKEN, or project setting
## godot_idle_mcp/token. Port: GODOT_IDLE_MCP_PORT or godot_idle_mcp/port
## (default 6510).
##
## Coordinates: every x/y the bridge takes or returns is in *viewport
## pixels*, the same space as the screenshot image. When the project scales
## its content (stretch modes, Window.content_scale_factor) the bridge maps
## them to window pixels before injecting input.

const BRIDGE_VERSION := "0.4.0"
const HELLO_PREFIX := "godot-idle-mcp/bridge:"
const MAX_REQUEST_BYTES := 65536
const CONNECTION_DEADLINE_MS := 10000
const MAX_LOG_ENTRIES := 200
const MAX_OFFLINE_SECONDS := 604800.0
const MAX_WAIT_MS := 120000
const MAX_PERFORMANCE_MS := 60000
const MAX_HOLD_MS := 10000
const MAX_TEXT_CHARS := 2000
const MAX_FOUND := 200
const MAX_FRAME_TIMES := 65536
const DEFAULT_TEXT_METAS := ["mcp_text"]

const KEY_NAMES := {
	"enter": KEY_ENTER, "escape": KEY_ESCAPE, "space": KEY_SPACE, "tab": KEY_TAB,
	"backspace": KEY_BACKSPACE, "delete": KEY_DELETE, "insert": KEY_INSERT,
	"up": KEY_UP, "down": KEY_DOWN, "left": KEY_LEFT, "right": KEY_RIGHT,
	"home": KEY_HOME, "end": KEY_END, "pageup": KEY_PAGEUP, "pagedown": KEY_PAGEDOWN,
	"shift": KEY_SHIFT, "ctrl": KEY_CTRL, "alt": KEY_ALT, "meta": KEY_META,
	"f1": KEY_F1, "f2": KEY_F2, "f3": KEY_F3, "f4": KEY_F4, "f5": KEY_F5, "f6": KEY_F6,
	"f7": KEY_F7, "f8": KEY_F8, "f9": KEY_F9, "f10": KEY_F10, "f11": KEY_F11, "f12": KEY_F12,
}

var _server := TCPServer.new()
var _token := ""
var _peers: Array = []  # Array of {peer: StreamPeerTCP, buffer: PackedByteArray, deadline: int}
var _logs: Array[String] = []
var _tree_count := 0
var _engine_log: Object = null  # log_capture.gd (Godot 4.5+ Logger), or null
var _frame_times := PackedInt64Array()  # ring of frame start times (usec), for performance
var _frame_next := 0
var _text_metas: Array = DEFAULT_TEXT_METAS.duplicate()


func _ready() -> void:
	if not OS.is_debug_build():
		return
	# Keep answering while the game pauses the tree (pause menus, dialogs).
	process_mode = Node.PROCESS_MODE_ALWAYS
	_token = OS.get_environment("GODOT_IDLE_MCP_TOKEN")
	if _token.is_empty():
		_token = str(ProjectSettings.get_setting("godot_idle_mcp/token", ""))
	if _token.is_empty():
		push_warning("[godot-idle-mcp] GODOT_IDLE_MCP_TOKEN not set; bridge NOT started.")
		return
	var metas: Variant = ProjectSettings.get_setting("godot_idle_mcp/text_metas", null)
	if metas is Array or metas is PackedStringArray:
		for m in metas:
			if not _text_metas.has(str(m)):
				_text_metas.append(str(m))
	_install_engine_log()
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


func _install_engine_log() -> void:
	# Logger arrived in Godot 4.5; load the capture script only where it exists
	# so the bridge still parses on older 4.x.
	if not ClassDB.class_exists("Logger") or not OS.has_method("add_logger"):
		_log("engine log capture unavailable (needs Godot 4.5+)")
		return
	var script: Variant = load("res://addons/godot_idle_mcp/log_capture.gd")
	if script == null:
		return
	_engine_log = script.new()
	OS.call("add_logger", _engine_log)


func _exit_tree() -> void:
	if _engine_log != null and OS.has_method("remove_logger"):
		OS.call("remove_logger", _engine_log)


func _process(_delta: float) -> void:
	if not _server.is_listening():
		return
	if _frame_times.size() < MAX_FRAME_TIMES:
		_frame_times.append(Time.get_ticks_usec())
	else:
		_frame_times[_frame_next] = Time.get_ticks_usec()
		_frame_next = (_frame_next + 1) % MAX_FRAME_TIMES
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
					_respond(peer, {"ok": false, "error": "Request too large.", "code": "BAD_REQUEST"})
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
		_respond(peer, {"ok": false, "error": "Request must be a JSON object.", "code": "BAD_REQUEST"})
		return
	var request: Dictionary = parsed
	if str(request.get("method", "")) == "hello" and not request.has("token"):
		_respond(peer, _hello(str(request.get("nonce", ""))))
		return
	if not _constant_time_equals(str(request.get("token", "")), _token):
		_log("rejected request with bad token")
		_respond(peer, {"ok": false, "error": "Invalid token. Check GODOT_IDLE_MCP_TOKEN matches on both sides.", "code": "AUTH_FAILED"})
		return
	var method := str(request.get("method", ""))
	var params: Dictionary = request.get("params", {}) if typeof(request.get("params", {})) == TYPE_DICTIONARY else {}
	_log("tool call: " + method)
	var outcome: Dictionary = await _dispatch(method, params)
	outcome["errors_total"] = _engine_log.error_count() if _engine_log != null else -1
	_respond(peer, outcome)


## Proof that this bridge knows the token, for a nonce the server picked.
## Answers no tool call and reveals nothing about the token itself.
func _hello(nonce: String) -> Dictionary:
	if nonce.length() < 32 or nonce.length() > 128 or not nonce.is_valid_hex_number(false):
		return {"ok": false, "error": "hello needs a hex nonce of 32-128 characters.", "code": "BAD_REQUEST"}
	var proof := Crypto.new().hmac_digest(HashingContext.HASH_SHA256, _token.to_utf8_buffer(),
		(HELLO_PREFIX + nonce).to_utf8_buffer())
	return {"ok": true, "result": {"proof": proof.hex_encode(), "bridge_version": BRIDGE_VERSION}}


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


func _fail(message: String, code: String = "BAD_REQUEST") -> Dictionary:
	_log("error: [%s] %s" % [code, message])
	return {"ok": false, "error": message, "code": code}


## _fail for an {"error": ..., "code": ...} dictionary from a helper.
func _fail_from(info: Dictionary) -> Dictionary:
	return _fail(str(info["error"]), str(info.get("code", "BAD_REQUEST")))


func _dispatch(method: String, params: Dictionary) -> Dictionary:
	match method:
		"ping":
			return _ok({"pong": true, "bridge_version": BRIDGE_VERSION})
		"game_info":
			return _ok(_game_info())
		"screenshot":
			return await _screenshot(params)
		"tap":
			return await _tap(_vec(params, "x", "y"), params)
		"swipe":
			return await _swipe(params)
		"key":
			return await _key(params)
		"action":
			return await _action(params)
		"type_text":
			return await _type_text(params)
		"find_nodes":
			return _find_nodes(params)
		"select_option":
			return await _select_option(params)
		"click":
			return await _click(params)
		"wait_for":
			return await _wait_for(params)
		"ui_audit":
			return _ok(_ui_audit(params))
		"scene_tree":
			var tree := _scene_tree(params)
			if tree.has("error"):
				return _fail_from(tree)
			return _ok(tree)
		"node_state":
			return _node_state(str(params.get("path", "")), params.get("properties", []))
		"set_time_scale":
			var scale := float(params.get("scale", 1.0))
			if scale < 0.05 or scale > 20.0:
				return _fail("scale out of range [0.05, 20].")
			Engine.time_scale = scale
			return _ok({"time_scale": Engine.time_scale})
		"set_paused":
			get_tree().paused = bool(params.get("paused", false))
			return _ok({"paused": get_tree().paused})
		"idle_state", "game_state":
			return _game_state(params)
		"advance_offline":
			return _advance_offline(float(params.get("seconds", 0)))
		"game_command":
			return await _game_command(str(params.get("name", "")), params.get("args", {}))
		"performance":
			return await _performance(params)
		"recent_logs":
			var limit := clampi(int(params.get("limit", 50)), 1, MAX_LOG_ENTRIES)
			return _ok({"logs": _logs.slice(maxi(0, _logs.size() - limit))})
		"engine_log":
			return _engine_log_read(params)
		_:
			return _fail("Unknown method '%s'." % method, "UNKNOWN_METHOD")


# ------------------------------------------------------------------ info

func _game_info() -> Dictionary:
	var scene := get_tree().current_scene
	var root := get_tree().root
	var visible_size := get_viewport().get_visible_rect().size
	var focused := get_viewport().gui_get_focus_owner()
	var hovered := get_viewport().gui_get_hovered_control()
	var actions: Array = []
	for a in InputMap.get_actions():
		if not str(a).begins_with("ui_"):
			actions.append(str(a))
	var info := {
		"godot_version": Engine.get_version_info().get("string", ""),
		"current_scene": scene.scene_file_path if scene else "",
		"current_scene_node": str(scene.get_path()) if scene else "",
		"viewport_width": int(visible_size.x),
		"viewport_height": int(visible_size.y),
		"window_width": root.size.x,
		"window_height": root.size.y,
		"content_scale_factor": root.content_scale_factor,
		"fps": Engine.get_frames_per_second(),
		"frames": Engine.get_process_frames(),
		"os": OS.get_name(),
		"debug_build": OS.is_debug_build(),
		"time_scale": Engine.time_scale,
		"paused": get_tree().paused,
		"focused_control": str(focused.get_path()) if focused else "",
		"hovered_control": str(hovered.get_path()) if hovered else "",
		"input_actions": actions,
		"autoloads": _autoload_names(),
		"engine_log": _engine_log != null,
		"has_mcp_debug": _debug_node() != null,
		"bridge_version": BRIDGE_VERSION,
	}
	var debug := _debug_node()
	if debug and debug.has_method("mcp_list_commands"):
		info["game_commands"] = _serialize(debug.call("mcp_list_commands"), 0)
	return info


## Frame times over the last (or, with wait, the next) `ms` milliseconds, plus
## what the engine counts right now. Real time, whatever Engine.time_scale is.
func _performance(params: Dictionary) -> Dictionary:
	var ms := clampi(int(params.get("ms", 3000)), 100, MAX_PERFORMANCE_MS)
	var wait := bool(params.get("wait", true))
	var before := _counters()
	if wait:
		await _sleep_ms(ms)
		await get_tree().process_frame
	var after := _counters()
	var from := Time.get_ticks_usec() - ms * 1000
	var frames := PackedFloat64Array()
	var previous := -1
	for i in _frame_times.size():
		var at := _frame_times[(_frame_next + i) % _frame_times.size()]
		# a frame that began before the window still counts if it ended inside it
		if previous >= 0 and at >= from:
			frames.append((at - previous) / 1000.0)
		previous = at
	if frames.is_empty():
		return _fail("No frame finished in the last %d ms." % ms, "TIMEOUT")
	var total := 0.0
	for f in frames:
		total += f
	var sorted := frames.duplicate()
	sorted.sort()
	var median := sorted[_rank_index(sorted.size(), 0.5)]
	var slow := 0
	for f in frames:
		if f > median * 2.0:
			slow += 1
	var result := {
		"frames": frames.size(),
		"seconds": snappedf(total / 1000.0, 0.001),
		"fps": snappedf(frames.size() / total * 1000.0, 0.1),
		"frame_ms": {
			"avg": snappedf(total / frames.size(), 0.01),
			"p50": snappedf(median, 0.01),
			"p95": snappedf(sorted[_rank_index(sorted.size(), 0.95)], 0.01),
			"p99": snappedf(sorted[_rank_index(sorted.size(), 0.99)], 0.01),
			"max": snappedf(sorted[sorted.size() - 1], 0.01),
		},
		"slow_frames": slow,
		"now": after,
		"vsync": DisplayServer.window_get_vsync_mode() != DisplayServer.VSYNC_DISABLED,
		"max_fps": Engine.max_fps,
	}
	if wait:
		var change := {}
		for k in ["nodes", "orphan_nodes", "objects", "memory_mb"]:
			change[k] = snappedf(after[k] - before[k], 0.01)
		result["change"] = change
	return _ok(result)


## Nearest-rank percentile: the smallest value at least `q` of the frames fit under.
func _rank_index(size: int, q: float) -> int:
	return clampi(ceili(size * q) - 1, 0, size - 1)


func _counters() -> Dictionary:
	return {
		"nodes": int(Performance.get_monitor(Performance.OBJECT_NODE_COUNT)),
		"orphan_nodes": int(Performance.get_monitor(Performance.OBJECT_ORPHAN_NODE_COUNT)),
		"objects": int(Performance.get_monitor(Performance.OBJECT_COUNT)),
		"memory_mb": snappedf(Performance.get_monitor(Performance.MEMORY_STATIC) / 1048576.0, 0.01),
		"draw_calls": int(Performance.get_monitor(Performance.RENDER_TOTAL_DRAW_CALLS_IN_FRAME)),
		"primitives": int(Performance.get_monitor(Performance.RENDER_TOTAL_PRIMITIVES_IN_FRAME)),
		"process_ms": snappedf(Performance.get_monitor(Performance.TIME_PROCESS) * 1000.0, 0.01),
		"physics_ms": snappedf(Performance.get_monitor(Performance.TIME_PHYSICS_PROCESS) * 1000.0, 0.01),
	}


func _autoload_names() -> Array:
	var out: Array = []
	var scene := get_tree().current_scene
	for child in get_tree().root.get_children():
		if child != scene:
			out.append(str(child.name))
	return out


# ------------------------------------------------------------ coordinates

## Viewport pixels -> window pixels (what Input.parse_input_event expects).
func _to_window(pos: Vector2) -> Vector2:
	return get_tree().root.get_final_transform() * pos


func _vec(params: Dictionary, kx: String, ky: String) -> Vector2:
	return Vector2(float(params.get(kx, 0)), float(params.get(ky, 0)))


## A control's rectangle in viewport pixels (canvas layers and transforms applied).
func _screen_rect(c: Control) -> Rect2:
	var xf := c.get_global_transform_with_canvas()
	var a := xf * Vector2.ZERO
	var b := xf * c.size
	return Rect2(a, b - a).abs()


func _node2d_pos(n: Node2D) -> Vector2:
	return n.get_global_transform_with_canvas().origin


# ------------------------------------------------------------- screenshot

func _screenshot(params: Dictionary) -> Dictionary:
	await RenderingServer.frame_post_draw
	var image := get_viewport().get_texture().get_image()
	if image == null or image.is_empty():
		return _fail("Screenshot failed: viewport image is empty (headless display? run with a renderer, e.g. under xvfb-run).", "RENDER_FAILED")
	var native := Vector2i(image.get_width(), image.get_height())
	var view := get_viewport().get_visible_rect().size
	var view_i := Vector2i(roundi(view.x), roundi(view.y))
	# With content scaling (stretch modes, content_scale_factor) the rendered
	# image is bigger than the viewport the game's coordinates live in. By
	# default the image is brought to viewport size so that one image pixel
	# is one tap/click coordinate; full_resolution keeps the native pixels.
	var full_res := bool(params.get("full_resolution", false))
	var scale := Vector2(float(native.x) / maxf(view.x, 1.0), float(native.y) / maxf(view.y, 1.0))
	if not full_res and native != view_i and view_i.x > 0 and view_i.y > 0:
		image.resize(view_i.x, view_i.y, Image.INTERPOLATE_BILINEAR)
		scale = Vector2.ONE
	var region: Variant = params.get("region", null)
	if region is Array and region.size() == 4:
		# region is in viewport pixels either way
		var r := Rect2i(roundi(float(region[0]) * scale.x), roundi(float(region[1]) * scale.y),
			roundi(float(region[2]) * scale.x), roundi(float(region[3]) * scale.y))
		r = r.intersection(Rect2i(Vector2i.ZERO, Vector2i(image.get_width(), image.get_height())))
		if r.size.x <= 0 or r.size.y <= 0:
			return _fail("region is outside the viewport (%dx%d)." % [view_i.x, view_i.y])
		image = image.get_region(r)
	var zoom := clampi(int(params.get("scale", 1)), 1, 4)
	if zoom > 1:
		# read small text: nearest-neighbour keeps pixel fonts crisp
		image.resize(image.get_width() * zoom, image.get_height() * zoom, Image.INTERPOLATE_NEAREST)
		scale *= float(zoom)
	var max_width := int(params.get("max_width", 0))
	if max_width > 0 and image.get_width() > max_width:
		var h := maxi(1, int(round(float(image.get_height()) * max_width / image.get_width())))
		scale *= float(max_width) / float(image.get_width())
		image.resize(max_width, h, Image.INTERPOLATE_BILINEAR)
	if image.get_format() != Image.FORMAT_RGBA8 and image.get_format() != Image.FORMAT_RGB8:
		image.convert(Image.FORMAT_RGBA8)
	var png := image.save_png_to_buffer()
	if png.is_empty():
		return _fail("Screenshot failed: PNG encoding returned no data.", "RENDER_FAILED")
	return _ok({
		"png_base64": Marshalls.raw_to_base64(png),
		"width": image.get_width(),
		"height": image.get_height(),
		"viewport_width": view_i.x,
		"viewport_height": view_i.y,
		"native_width": native.x,
		"native_height": native.y,
		"pixels_per_unit": snappedf(scale.x, 0.0001),
	})


# ------------------------------------------------------------------ input

func _mouse_button(pos: Vector2, pressed: bool, button: int, double := false) -> void:
	var ev := InputEventMouseButton.new()
	ev.button_index = button
	ev.position = _to_window(pos)
	ev.global_position = ev.position
	ev.pressed = pressed
	ev.double_click = double and pressed
	ev.button_mask = (1 << (button - 1)) if pressed else 0
	Input.parse_input_event(ev)


func _mouse_move(pos: Vector2, previous: Vector2, mask: int) -> void:
	var ev := InputEventMouseMotion.new()
	ev.position = _to_window(pos)
	ev.global_position = ev.position
	ev.relative = _to_window(pos) - _to_window(previous)
	ev.button_mask = mask
	Input.parse_input_event(ev)


func _touch(pos: Vector2, pressed: bool) -> void:
	var ev := InputEventScreenTouch.new()
	ev.index = 0
	ev.position = _to_window(pos)
	ev.pressed = pressed
	Input.parse_input_event(ev)


## Tap at viewport coordinates. Default sends a real mouse click (move,
## press, release) so GUI hover/press logic runs as for a player. touch=true
## sends screen-touch events instead (the project's emulate_mouse_from_touch
## setting then decides whether GUI also sees a click).
func _tap(pos: Vector2, params: Dictionary) -> Dictionary:
	var button := clampi(int(params.get("button", MOUSE_BUTTON_LEFT)), 1, 3)
	var double := bool(params.get("double", false))
	var touch := bool(params.get("touch", false))
	var hold_ms := clampi(int(params.get("hold_ms", 0)), 0, MAX_HOLD_MS)
	var hit := ""
	if touch:
		_touch(pos, true)
		if hold_ms > 0:
			await _sleep_ms(hold_ms)
		else:
			await get_tree().process_frame
		_touch(pos, false)
		await get_tree().process_frame
	else:
		_mouse_move(pos, pos, 0)
		await get_tree().process_frame
		var hovered := get_viewport().gui_get_hovered_control()
		hit = str(hovered.get_path()) if hovered else ""
		for n in (2 if double else 1):
			_mouse_button(pos, true, button, double and n == 1)
			if hold_ms > 0:
				await _sleep_ms(hold_ms)
			else:
				await get_tree().process_frame
			_mouse_button(pos, false, button)
			await get_tree().process_frame
	return _ok({"tapped": [pos.x, pos.y], "control_under_pointer": hit})


func _swipe(params: Dictionary) -> Dictionary:
	var from := _vec(params, "x1", "y1")
	var to := _vec(params, "x2", "y2")
	var duration_ms := clampi(int(params.get("duration_ms", 300)), 0, 5000)
	var touch := bool(params.get("touch", true))
	var steps := maxi(1, duration_ms / 16)
	if touch:
		_touch(from, true)
	else:
		_mouse_move(from, from, 0)
		_mouse_button(from, true, MOUSE_BUTTON_LEFT)
	var previous := from
	for i in range(1, steps + 1):
		var pos := from.lerp(to, float(i) / float(steps))
		if touch:
			var drag := InputEventScreenDrag.new()
			drag.index = 0
			drag.position = _to_window(pos)
			drag.relative = _to_window(pos) - _to_window(previous)
			Input.parse_input_event(drag)
		else:
			_mouse_move(pos, previous, MOUSE_BUTTON_MASK_LEFT)
		previous = pos
		if duration_ms > 0:
			await _sleep_ms(float(duration_ms) / float(steps))
		else:
			await get_tree().process_frame
	if touch:
		_touch(to, false)
	else:
		_mouse_button(to, false, MOUSE_BUTTON_LEFT)
	await get_tree().process_frame
	return _ok({"swiped_from": [from.x, from.y], "swiped_to": [to.x, to.y], "duration_ms": duration_ms, "touch": touch})


func _keycode(name: String) -> int:
	var lowered := name.to_lower()
	if KEY_NAMES.has(lowered):
		return int(KEY_NAMES[lowered])
	if name.length() == 1:
		return OS.find_keycode_from_string(name.to_upper())
	return KEY_NONE


func _send_key(keycode: int, pressed: bool, mods: Array, unicode := 0) -> void:
	var event := InputEventKey.new()
	event.keycode = keycode
	event.physical_keycode = keycode
	event.unicode = unicode
	event.pressed = pressed
	event.shift_pressed = mods.has("shift")
	event.ctrl_pressed = mods.has("ctrl")
	event.alt_pressed = mods.has("alt")
	event.meta_pressed = mods.has("meta")
	Input.parse_input_event(event)


func _key(params: Dictionary) -> Dictionary:
	var name := str(params.get("name", ""))
	var keycode := _keycode(name)
	if keycode == KEY_NONE:
		return _fail("Unknown key '%s'." % name, "UNKNOWN_INPUT")
	var mods: Array = []
	for m in params.get("modifiers", []):
		var mod := str(m).to_lower()
		if not ["shift", "ctrl", "alt", "meta"].has(mod):
			return _fail("Unknown modifier '%s' (shift/ctrl/alt/meta)." % mod, "UNKNOWN_INPUT")
		mods.append(mod)
	var hold_ms := clampi(int(params.get("hold_ms", 0)), 0, MAX_HOLD_MS)
	for mod in mods:
		_send_key(int(KEY_NAMES[mod]), true, mods)
	var unicode := 0
	if name.length() == 1 and mods.is_empty():
		unicode = name.unicode_at(0)
	_send_key(keycode, true, mods, unicode)
	if hold_ms > 0:
		await _sleep_ms(hold_ms)
	else:
		await get_tree().process_frame
	_send_key(keycode, false, mods)
	for mod in mods:
		_send_key(int(KEY_NAMES[mod]), false, [])
	await get_tree().process_frame
	return _ok({"key": name, "modifiers": mods, "hold_ms": hold_ms})


## Press an InputMap action (as defined in Project Settings > Input Map) for
## hold_ms. Uses InputEventAction so both Input.is_action_pressed() polling
## and _input/_unhandled_input handlers see it.
func _action(params: Dictionary) -> Dictionary:
	var name := str(params.get("name", ""))
	if not InputMap.has_action(name):
		var known: Array = []
		for a in InputMap.get_actions():
			if not str(a).begins_with("ui_"):
				known.append(str(a))
		return _fail("Unknown input action '%s'. Project actions: %s" % [name, ", ".join(known)], "UNKNOWN_INPUT")
	var hold_ms := clampi(int(params.get("hold_ms", 100)), 0, MAX_HOLD_MS)
	var strength := clampf(float(params.get("strength", 1.0)), 0.0, 1.0)
	var ev := InputEventAction.new()
	ev.action = name
	ev.pressed = true
	ev.strength = strength
	Input.parse_input_event(ev)
	if hold_ms > 0:
		await _sleep_ms(hold_ms)
	else:
		await get_tree().process_frame
	var up := InputEventAction.new()
	up.action = name
	up.pressed = false
	Input.parse_input_event(up)
	await get_tree().process_frame
	return _ok({"action": name, "hold_ms": hold_ms, "strength": strength})


## Type text (any Unicode, e.g. Chinese names) into the focused control, or
## into the control picked by path/text first. clear=true empties a LineEdit
## or TextEdit with ctrl+a / backspace, submit=true presses enter afterwards.
func _type_text(params: Dictionary) -> Dictionary:
	var text := str(params.get("text", ""))
	if text.length() > MAX_TEXT_CHARS:
		return _fail("text too long (max %d chars)." % MAX_TEXT_CHARS)
	var target: Control = null
	if params.has("path") or params.has("text_match") or params.has("name") or params.has("type"):
		var picked := _pick(params, true)
		if picked.has("error"):
			return _fail_from(picked)
		target = picked["node"]
		if not target.is_visible_in_tree():
			return _fail("Target '%s' is not visible." % target.get_path(), "NOT_VISIBLE")
		target.grab_focus()
		await get_tree().process_frame
	else:
		target = get_viewport().gui_get_focus_owner()
	if target == null:
		return _fail("No control has keyboard focus. Pass path/text_match to pick the field (use find_nodes).", "NO_FOCUS")
	if bool(params.get("clear", false)):
		_send_key(KEY_A, true, ["ctrl"])
		_send_key(KEY_A, false, ["ctrl"])
		_send_key(KEY_BACKSPACE, true, [])
		_send_key(KEY_BACKSPACE, false, [])
	for i in text.length():
		var code := text.unicode_at(i)
		if code == 10:
			_send_key(KEY_ENTER, true, [])
			_send_key(KEY_ENTER, false, [])
			continue
		var ev := InputEventKey.new()
		ev.unicode = code
		ev.keycode = KEY_NONE
		ev.pressed = true
		Input.parse_input_event(ev)
		var up := InputEventKey.new()
		up.unicode = code
		up.pressed = false
		Input.parse_input_event(up)
	await get_tree().process_frame
	if bool(params.get("submit", false)):
		_send_key(KEY_ENTER, true, [])
		_send_key(KEY_ENTER, false, [])
		await get_tree().process_frame
	var result := {"typed": text.length(), "target": str(target.get_path()) if is_instance_valid(target) else ""}
	if is_instance_valid(target):
		var now: Variant = _node_text(target)
		if now != null:
			result["text_now"] = now
	return _ok(result)


func _sleep_ms(ms: float) -> void:
	# process_always + ignore_time_scale: waits are real time even when the
	# game is paused or fast-forwarded.
	await get_tree().create_timer(ms / 1000.0, true, false, true).timeout


# ------------------------------------------------------------ node search

## What a player reads on a node: button/label/field text, rich text, or a
## string meta (default "mcp_text"; add more with the project setting
## godot_idle_mcp/text_metas, e.g. ["words"] for picture buttons).
func _node_text(n: Node) -> Variant:
	if n is Button or n is Label or n is LinkButton:
		var t := str(n.get("text"))
		if not t.is_empty():
			return t
	elif n is LineEdit:
		var le := n as LineEdit
		if le.text.is_empty():
			return le.placeholder_text
		# a password field never echoes what was typed into it (find_nodes, type_text's text_now, snapshots)
		return "•".repeat(le.text.length()) if le.secret else le.text
	elif n is TextEdit:
		return (n as TextEdit).text
	elif n is RichTextLabel:
		return (n as RichTextLabel).get_parsed_text()
	for meta in _text_metas:
		if n.has_meta(meta):
			return str(n.get_meta(meta))
	return null


func _visible(n: Node) -> bool:
	if n is CanvasItem:
		return (n as CanvasItem).is_visible_in_tree()
	return true


func _matches(n: Node, params: Dictionary) -> bool:
	var want_text := str(params.get("text_match", ""))
	if not want_text.is_empty():
		# what it shows, or else its tooltip (picture buttons often only have one)
		var shown: Array = []
		var t: Variant = _node_text(n)
		if t != null:
			shown.append(str(t))
		if n is Control and not (n as Control).tooltip_text.is_empty():
			shown.append((n as Control).tooltip_text)
		var exact := bool(params.get("exact", false))
		var hit := false
		for candidate in shown:
			if (exact and candidate == want_text) or (not exact and str(candidate).findn(want_text) >= 0):
				hit = true
				break
		if not hit:
			return false
	var want_name := str(params.get("name", ""))
	if not want_name.is_empty() and not str(n.name).matchn(want_name):
		return false
	var want_type := str(params.get("type", ""))
	if not want_type.is_empty() and not n.is_class(want_type):
		var scr: Variant = n.get_script()
		if scr == null or str(scr.get_global_name()) != want_type:
			return false
	var want_group := str(params.get("group", ""))
	if not want_group.is_empty() and not n.is_in_group(want_group):
		return false
	if bool(params.get("visible_only", true)) and not _visible(n):
		return false
	if bool(params.get("interactive_only", false)):
		if not (n is BaseButton or n is LineEdit or n is TextEdit or n is Range or n is ItemList or n is Tree or n is TabBar):
			return false
		if n is BaseButton and (n as BaseButton).disabled:
			return false
	return true


func _search_root(params: Dictionary) -> Node:
	var root_path := str(params.get("root", ""))
	if root_path.is_empty():
		return get_tree().root
	return _resolve(root_path)


func _resolve(path: String) -> Node:
	if path.is_empty():
		return null
	var node := get_tree().root.get_node_or_null(path)
	if node == null and get_tree().current_scene:
		node = get_tree().current_scene.get_node_or_null(path)
	return node


func _collect(n: Node, params: Dictionary, out: Array, limit: int) -> void:
	if out.size() >= limit:
		return
	if n == self:
		return
	if bool(params.get("visible_only", true)) and n is CanvasItem and not (n as CanvasItem).visible:
		return  # hidden subtree
	if _matches(n, params):
		out.append(n)
	for child in n.get_children():
		_collect(child, params, out, limit)


func _describe(n: Node) -> Dictionary:
	var d := {"path": str(n.get_path()), "name": str(n.name), "type": n.get_class()}
	var scr: Variant = n.get_script()
	if scr != null and not str(scr.get_global_name()).is_empty():
		d["script_class"] = str(scr.get_global_name())
	var t: Variant = _node_text(n)
	if t != null:
		d["text"] = str(t).substr(0, 200)
	if n is Control:
		var c := n as Control
		var r := _screen_rect(c)
		d["rect"] = _rect_list(r)
		d["center"] = [roundi(r.get_center().x), roundi(r.get_center().y)]
		if not c.tooltip_text.is_empty():
			d["tooltip"] = c.tooltip_text.substr(0, 200)
		var clip := _clip_rect(c)
		if clip.size.x > 0 and not clip.encloses(r.grow(-0.5)):
			# scrolled out of its list, or cut by a parent with clip_contents
			d["clipped"] = "hidden" if not clip.intersects(r) else "partly"
		if c.has_focus():
			d["focused"] = true
	elif n is Node2D:
		var p := _node2d_pos(n as Node2D)
		d["center"] = [roundi(p.x), roundi(p.y)]
	if n is TextureButton or n is TextureRect:
		var tex: Texture2D = (n as TextureButton).texture_normal if n is TextureButton else (n as TextureRect).texture
		if tex is AtlasTexture and (tex as AtlasTexture).atlas != null:
			tex = (tex as AtlasTexture).atlas
		if tex != null and not tex.resource_path.is_empty():
			d["texture"] = tex.resource_path.get_file()
	if n is BaseButton:
		d["disabled"] = (n as BaseButton).disabled
		if (n as BaseButton).toggle_mode:
			d["pressed"] = (n as BaseButton).button_pressed
	d["visible"] = _visible(n)
	return d


## Hotspots: things the player sees and clicks that are not Controls (a tab
## row drawn in _draw(), NPCs and objects in the world). The game lists them
## in mcp_get_hotspots() on its mcp_debug node as
## [{text, rect: [x, y, w, h] in viewport pixels, id?, kind?}]; find_nodes,
## click and wait_for then treat them like nodes (type "Hotspot", path
## "hotspot:<id>").
func _hotspots() -> Array:
	var debug := _debug_node()
	if debug == null or not debug.has_method("mcp_get_hotspots"):
		return []
	var raw: Variant = debug.call("mcp_get_hotspots")
	var out: Array = []
	if not (raw is Array):
		return out
	for i in (raw as Array).size():
		var h: Variant = raw[i]
		if not (h is Dictionary) or not (h.get("rect") is Array) or (h["rect"] as Array).size() != 4:
			continue
		var r: Array = h["rect"]
		var rect := Rect2(float(r[0]), float(r[1]), float(r[2]), float(r[3]))
		var id := str(h.get("id", i))
		var d := {"path": "hotspot:" + id, "name": id, "type": "Hotspot", "text": str(h.get("text", "")).substr(0, 200),
			"rect": _rect_list(rect), "center": [roundi(rect.get_center().x), roundi(rect.get_center().y)], "visible": true}
		if h.has("kind"):
			d["kind"] = str(h["kind"])
		out.append(d)
	return out


func _hotspot_matches(h: Dictionary, params: Dictionary) -> bool:
	if not str(params.get("root", "")).is_empty() or not str(params.get("group", "")).is_empty():
		return false
	var want_type := str(params.get("type", ""))
	if not want_type.is_empty() and want_type != "Hotspot":
		return false
	var want_text := str(params.get("text_match", ""))
	if not want_text.is_empty():
		var shown := str(h.get("text", ""))
		if bool(params.get("exact", false)):
			if shown != want_text:
				return false
		elif shown.findn(want_text) < 0:
			return false
	var want_name := str(params.get("name", ""))
	if not want_name.is_empty() and not str(h["name"]).matchn(want_name):
		return false
	return not (want_text.is_empty() and want_name.is_empty() and want_type.is_empty())


func _hotspot_by(params: Dictionary) -> Dictionary:
	var path := str(params.get("path", ""))
	var hits: Array = []
	for h in _hotspots():
		if (path.begins_with("hotspot:") and h["path"] == path) or (path.is_empty() and _hotspot_matches(h, params)):
			hits.append(h)
	return {"hits": hits}


func _find_nodes(params: Dictionary) -> Dictionary:
	var root := _search_root(params)
	if root == null:
		return _fail("root not found: '%s'." % params.get("root", ""), "NODE_NOT_FOUND")
	var limit := clampi(int(params.get("limit", 50)), 1, MAX_FOUND)
	var found: Array = []
	_collect(root, params, found, limit + 1)
	var out: Array = []
	for n in found.slice(0, limit):
		out.append(_describe(n))
	var more := found.size() > limit
	for h in _hotspots():
		if _hotspot_matches(h, params) or (bool(params.get("interactive_only", false)) and str(params.get("root", "")).is_empty() \
				and str(params.get("text_match", "")).is_empty() and str(params.get("name", "")).is_empty() and str(params.get("type", "")).is_empty()):
			if out.size() >= limit:
				more = true
				break
			out.append(h)
	return _ok({"nodes": out, "count": out.size(), "truncated": more})


## One node from path, or the index-th match of the search params.
func _pick(params: Dictionary, need_control: bool) -> Dictionary:
	var node: Node = null
	var path := str(params.get("path", ""))
	if path.begins_with("hotspot:"):
		var hs: Array = _hotspot_by(params)["hits"]
		if hs.is_empty():
			return {"error": "Hotspot not found: '%s'. Use find_nodes." % path, "code": "NODE_NOT_FOUND"}
		return {"hotspot": hs[0]}
	if not path.is_empty():
		node = _resolve(path)
		if node == null:
			return {"error": "Node not found: '%s'. Use find_nodes or scene_tree." % path, "code": "NODE_NOT_FOUND"}
	else:
		var root := _search_root(params)
		if root == null:
			return {"error": "root not found: '%s'." % params.get("root", ""), "code": "NODE_NOT_FOUND"}
		var found: Array = []
		_collect(root, params, found, MAX_FOUND)
		var index := int(params.get("index", 0))
		if not params.has("index") and found.size() > 1 and not str(params.get("text_match", "")).is_empty():
			found = _rank(found, str(params["text_match"]))
		if not need_control:
			for h in _hotspot_by(params)["hits"]:
				found.append(h)
		if found.is_empty():
			return {"error": "No node matches %s. Try find_nodes with a looser query." % JSON.stringify(_query_of(params)), "code": "NODE_NOT_FOUND"}
		if index < 0 or index >= found.size():
			return {"error": "index %d out of range: %d nodes match." % [index, found.size()], "code": "NODE_NOT_FOUND"}
		if found[index] is Dictionary:
			return {"hotspot": found[index]}
		node = found[index]
	if need_control and not (node is Control):
		return {"error": "'%s' is a %s, not a Control." % [node.get_path(), node.get_class()], "code": "WRONG_TYPE"}
	return {"node": node}


## Several nodes match a text: the one a player means is the control whose
## whole text is that word, that can be clicked, and that is enabled — not a
## label or a description that merely contains it. Stable otherwise.
func _rank(found: Array, want: String) -> Array:
	var scored: Array = []
	for i in found.size():
		var n: Node = found[i]
		var score := 0
		var t: Variant = _node_text(n)
		if t != null and (str(t) == want or str(t).strip_edges() == want):
			score += 4
		if n is BaseButton or n is LineEdit or n is TextEdit or n is OptionButton:
			score += 2
			if not (n is BaseButton and (n as BaseButton).disabled):
				score += 1
		scored.append([score, i, n])
	scored.sort_custom(func(a: Array, b: Array) -> bool: return a[0] > b[0] or (a[0] == b[0] and a[1] < b[1]))
	var out: Array = []
	for e in scored:
		out.append(e[2])
	return out


func _query_of(params: Dictionary) -> Dictionary:
	var q := {}
	for k in ["text_match", "exact", "name", "type", "group", "root", "visible_only", "interactive_only"]:
		if params.has(k):
			q[k] = params[k]
	return q


## Pick an OptionButton entry by its text or index (its popup is a separate
## window that synthetic pointer events don't reach reliably).
func _select_option(params: Dictionary) -> Dictionary:
	var q := params.duplicate()
	if not q.has("path") and not q.has("type"):
		q["type"] = "OptionButton"
	var picked := _pick(q, true)
	if picked.has("error"):
		return _fail_from(picked)
	if not (picked.get("node") is OptionButton):
		return _fail("'%s' is not an OptionButton." % picked["node"].get_path(), "WRONG_TYPE")
	var ob := picked["node"] as OptionButton
	if ob.disabled or not ob.is_visible_in_tree():
		return _fail("'%s' is disabled or hidden." % ob.get_path(), "DISABLED")
	var items: Array = []
	for i in ob.item_count:
		items.append(ob.get_item_text(i))
	var idx := -1
	if params.has("item_index"):
		idx = int(params["item_index"])
	else:
		var want := str(params.get("item", ""))
		for i in items.size():
			if items[i] == want:
				idx = i
				break
		if idx < 0 and not bool(params.get("exact", false)):
			for i in items.size():
				if str(items[i]).findn(want) >= 0:
					idx = i
					break
	if idx < 0 or idx >= items.size():
		return _fail("No entry %s in %s. Entries: %s" % [params.get("item", params.get("item_index")), ob.get_path(), items], "ITEM_NOT_FOUND")
	if ob.is_item_disabled(idx):
		return _fail("Entry '%s' is disabled." % items[idx], "DISABLED")
	ob.select(idx)
	ob.item_selected.emit(idx)
	await get_tree().process_frame
	return _ok({"selected": items[idx], "index": idx, "items": items})


## Click a node by path or by what it shows (text_match), the way a player
## would: a real pointer click at its centre. Fails clearly when the node is
## hidden, disabled, off screen, or covered by another control.
func _click(params: Dictionary) -> Dictionary:
	var picked := _pick(params, false)
	if picked.has("error"):
		return _fail_from(picked)
	if picked.has("hotspot"):
		var h: Dictionary = picked["hotspot"]
		var at := Vector2(float(h["center"][0]), float(h["center"][1]))
		if not get_viewport().get_visible_rect().has_point(at):
			return _fail("hotspot '%s' centre %s is outside the viewport." % [h["path"], at], "OUT_OF_VIEW")
		var hres: Dictionary = await _tap(at, params)
		if hres.get("ok", false):
			hres["result"]["target"] = h
		return hres
	var node: Node = picked["node"]
	var center := Vector2.ZERO
	if node is Control:
		var c := node as Control
		if not c.is_visible_in_tree():
			return _fail("'%s' is not visible." % c.get_path(), "NOT_VISIBLE")
		if c is BaseButton and (c as BaseButton).disabled:
			return _fail("'%s' is disabled." % c.get_path(), "DISABLED")
		center = _screen_rect(c).get_center()
		var clip := _clip_rect(c)
		if clip.size.x > 0 and not clip.has_point(center):
			# scrolled out of its list: scroll the lists it is in (innermost first) so it sits in their middle,
			# as a player would (clear of a scroll bar, which ensure_control_visible may leave it under)
			var p := c.get_parent()
			while p != null:
				if p is ScrollContainer:
					var sc := p as ScrollContainer
					var off := c.get_global_rect().get_center() - sc.get_global_rect().get_center()
					sc.scroll_vertical += int(off.y)
					sc.scroll_horizontal += int(off.x)
				p = p.get_parent()
			await get_tree().process_frame
			await get_tree().process_frame
			center = _screen_rect(c).get_center()
			clip = _clip_rect(c)
		if clip.size.x > 0 and not clip.has_point(center):
			return _fail("'%s' is cut off by %s (not in a list that can scroll to it)." % [c.get_path(), _rect_list(clip)], "OUT_OF_VIEW")
	elif node is Node2D:
		center = _node2d_pos(node as Node2D)
	else:
		return _fail("'%s' (%s) has no position to click." % [node.get_path(), node.get_class()], "WRONG_TYPE")
	var view := get_viewport().get_visible_rect()
	if not view.has_point(center):
		return _fail("'%s' centre %s is outside the viewport %s." % [node.get_path(), center, view.size], "OUT_OF_VIEW")
	var target_path := str(node.get_path())
	var target_info := _describe(node)
	var watch_cover := node is Control and not bool(params.get("touch", false)) \
		and (node as Control).mouse_filter != Control.MOUSE_FILTER_IGNORE
	var result: Dictionary = await _tap(center, params)
	if not result.get("ok", false):
		return result
	var info: Dictionary = result["result"]
	info["target"] = target_info
	# the click may free the node (screens that rebuild themselves): only the
	# values taken before the click are used from here on
	if not is_instance_valid(node):
		info["target_freed"] = true
	var under := str(info.get("control_under_pointer", ""))
	if watch_cover:
		if under.is_empty():
			info["warning"] = "No control was under the pointer at the target's centre."
		elif not (under == target_path or under.begins_with(target_path + "/")):
			info["warning"] = "Another control was under the pointer: %s. The click may have gone to it instead (overlap / z-order / mouse_filter?)." % under
	return _ok(info)


# ---------------------------------------------------------------- waiting

## Wait until a condition holds, checking every frame (real time, so it works
## while paused or fast-forwarded). Conditions (pick one):
##   node query (path/text_match/name/type/group) + state "exists"|"visible"|"gone"|"enabled"
##   property: node path + property + equals (or changed: true)
##   scene: current scene file path equals
##   state_key: dotted key in mcp_get_state() + equals (or changed: true)
##   log_contains: text appears in the engine log after the call starts
##   frames / ms: plain wait
func _wait_for(params: Dictionary) -> Dictionary:
	var timeout_ms := clampi(int(params.get("timeout_ms", 10000)), 0, MAX_WAIT_MS)
	var start := Time.get_ticks_msec()
	if params.has("frames"):
		var frames := clampi(int(params["frames"]), 1, 3600)
		for i in frames:
			await get_tree().process_frame
		return _ok({"met": true, "waited_ms": Time.get_ticks_msec() - start, "frames": frames})
	if params.has("ms"):
		var ms := clampi(int(params["ms"]), 0, MAX_WAIT_MS)
		await _sleep_ms(ms)
		return _ok({"met": true, "waited_ms": Time.get_ticks_msec() - start})
	var log_from: int = _engine_log.last_id() if _engine_log != null else 0
	var probe: Dictionary = _probe(params, log_from, null, true)
	if probe.has("error"):
		return _fail_from(probe)
	var initial: Variant = probe.get("value")
	while true:
		if bool(probe.get("met", false)):
			return _ok({"met": true, "waited_ms": Time.get_ticks_msec() - start, "value": _serialize(probe.get("value"), 0)})
		if Time.get_ticks_msec() - start >= timeout_ms:
			break
		await get_tree().process_frame
		probe = _probe(params, log_from, initial, false)
		if probe.has("error"):
			return _fail_from(probe)
	return _fail("Timed out after %d ms waiting for %s. Last value: %s" % [
		timeout_ms, JSON.stringify(_condition_of(params)), JSON.stringify(_serialize(probe.get("value"), 0))], "TIMEOUT")


func _condition_of(params: Dictionary) -> Dictionary:
	var c := _query_of(params)
	for k in ["path", "state", "property", "equals", "scene", "state_key", "changed", "log_contains"]:
		if params.has(k):
			c[k] = params[k]
	return c


func _changed(value: Variant, initial: Variant, first: bool) -> bool:
	if first:
		return false
	return JSON.stringify(_serialize(value, 0)) != JSON.stringify(_serialize(initial, 0))


func _probe(params: Dictionary, log_from: int, initial: Variant, first: bool) -> Dictionary:
	if params.has("log_contains"):
		if _engine_log == null:
			return {"error": "log_contains needs engine log capture (Godot 4.5+).", "code": "UNSUPPORTED"}
		var hits: Dictionary = _engine_log.read(log_from, [], str(params["log_contains"]), 1)
		var entries: Array = hits["entries"]
		return {"met": not entries.is_empty(), "value": entries[0]["text"] if not entries.is_empty() else null}
	if params.has("scene"):
		var scene := get_tree().current_scene
		var now := scene.scene_file_path if scene else ""
		return {"met": now == str(params["scene"]), "value": now}
	if params.has("state_key"):
		var debug := _debug_node()
		if debug == null or not debug.has_method("mcp_get_state"):
			return {"error": "state_key needs a node in group 'mcp_debug' with mcp_get_state().", "code": "NOT_IMPLEMENTED"}
		var value: Variant = _dig(debug.call("mcp_get_state"), str(params["state_key"]))
		if bool(params.get("changed", false)):
			return {"met": _changed(value, initial, first), "value": value}
		return {"met": _equals(value, params.get("equals")), "value": value}
	if params.has("property"):
		var target := _resolve(str(params.get("path", "")))
		if target == null:
			return {"met": false, "value": "<node not found>"}
		var prop := str(params["property"])
		var value: Variant = target.get(prop) if _has_property(target, prop) else "<no such property>"
		if bool(params.get("changed", false)):
			return {"met": _changed(value, initial, first), "value": value}
		return {"met": _equals(value, params.get("equals")), "value": value}
	# node query
	var state_want := str(params.get("state", "visible"))
	if not ["exists", "visible", "gone", "enabled"].has(state_want):
		return {"error": "state must be exists, visible, gone or enabled."}
	var query := params.duplicate()
	query["visible_only"] = state_want != "exists"
	var node: Node = null
	if str(params.get("path", "")).begins_with("hotspot:"):
		var hp: Array = _hotspot_by(params)["hits"]
		var hwhere: Variant = hp[0]["path"] if not hp.is_empty() else null
		return {"met": hp.is_empty() if state_want == "gone" else not hp.is_empty(), "value": hwhere}
	if params.has("path"):
		node = _resolve(str(params["path"]))
		if node != null and query["visible_only"] and not _visible(node):
			node = null
	elif params.has("text_match") or params.has("name") or params.has("type") or params.has("group"):
		var found: Array = []
		var root := _search_root(params)
		if root != null:
			_collect(root, query, found, 1)
		node = found[0] if not found.is_empty() else null
		if node == null and state_want != "enabled":
			var hs: Array = _hotspot_by(params)["hits"]
			if not hs.is_empty():
				return {"met": state_want != "gone", "value": hs[0]["path"]}
	else:
		return {"error": "wait_for needs a condition: path/text_match/name/type/group, property, scene, state_key, log_contains, frames or ms."}
	var where: Variant = str(node.get_path()) if node else null
	match state_want:
		"gone":
			return {"met": node == null, "value": where}
		"enabled":
			return {"met": node != null and not (node is BaseButton and (node as BaseButton).disabled), "value": where}
	return {"met": node != null, "value": where}


func _dig(value: Variant, dotted: String) -> Variant:
	var cur: Variant = value
	for part in dotted.split("."):
		if cur is Dictionary and (cur as Dictionary).has(part):
			cur = cur[part]
		elif cur is Array and part.is_valid_int() and int(part) < (cur as Array).size():
			cur = cur[int(part)]
		else:
			return null
	return cur


func _equals(value: Variant, want: Variant) -> bool:
	if (typeof(value) == TYPE_INT or typeof(value) == TYPE_FLOAT) and (typeof(want) == TYPE_INT or typeof(want) == TYPE_FLOAT):
		return is_equal_approx(float(value), float(want))
	return JSON.stringify(_serialize(value, 0)) == JSON.stringify(want)


func _has_property(node: Object, prop: String) -> bool:
	for info in node.get_property_list():
		if str(info.get("name", "")) == prop:
			return true
	return false


# ---------------------------------------------------------------- UI audit

## Generic layout checks on visible controls, the kind a human catches by
## eye: text cut off by its box, controls outside the screen, buttons
## covering each other, clickable controls with no size.
func _ui_audit(params: Dictionary) -> Dictionary:
	var root := _search_root(params)
	if root == null:
		root = get_tree().root
	var limit := clampi(int(params.get("limit", 100)), 1, 500)
	var view := get_viewport().get_visible_rect()
	var issues: Array = []
	var controls: Array = []
	_collect(root, {"type": "Control", "visible_only": true}, controls, 5000)
	var buttons: Array = []
	for n in controls:
		if issues.size() >= limit:
			break
		var c := n as Control
		var r := _screen_rect(c)
		var interactive := c is BaseButton or c is LineEdit or c is TextEdit
		if interactive and c.mouse_filter != Control.MOUSE_FILTER_IGNORE:
			if r.size.x < 1 or r.size.y < 1:
				issues.append({"kind": "zero_size", "path": str(c.get_path()), "rect": _rect_list(r)})
				continue
			if not view.grow(0.5).encloses(r) and not _clipped_away(c):
				var shown: Variant = _node_text(c)
				issues.append({"kind": "offscreen", "path": str(c.get_path()), "rect": _rect_list(r), "text": str(shown) if shown != null else ""})
			if c is BaseButton and not (c as BaseButton).disabled and not _clipped_away(c):
				buttons.append([c, r])
		var cut := _text_cut(c)
		if not cut.is_empty():
			cut["path"] = str(c.get_path())
			cut["rect"] = _rect_list(r)
			issues.append(cut)
	# buttons on top of each other (neither inside the other in the tree)
	for i in buttons.size():
		for j in range(i + 1, buttons.size()):
			if issues.size() >= limit:
				break
			var a: Control = buttons[i][0]
			var b: Control = buttons[j][0]
			if a.is_ancestor_of(b) or b.is_ancestor_of(a):
				continue
			var ra: Rect2 = buttons[i][1]
			var rb: Rect2 = buttons[j][1]
			var overlap := ra.intersection(rb)
			var smaller := minf(ra.get_area(), rb.get_area())
			if smaller > 0 and overlap.get_area() > smaller * 0.3:
				issues.append({"kind": "overlap", "path": str(a.get_path()), "other": str(b.get_path()),
					"rect": _rect_list(ra), "other_rect": _rect_list(rb), "overlap_ratio": snappedf(overlap.get_area() / smaller, 0.01)})
	return {"issues": issues, "count": issues.size(), "checked_controls": controls.size(), "viewport": [view.size.x, view.size.y]}


func _rect_list(r: Rect2) -> Array:
	return [roundi(r.position.x), roundi(r.position.y), roundi(r.size.x), roundi(r.size.y)]


## Inside a scroll container or a clipping parent: off-screen there is normal.
## The area left visible by every clipping ancestor (scroll lists, panels
## with clip_contents) intersected, or an empty rect when nothing clips the
## control. Fully clipped away: a zero-size rect at the first overlap point.
func _clip_rect(c: Control) -> Rect2:
	var up := c.get_parent()
	var clip := Rect2()
	var any := false
	while up:
		if up is Control and (up is ScrollContainer or (up as Control).clip_contents):
			var r := _screen_rect(up as Control)
			clip = r if not any else clip.intersection(r)
			any = true
		up = up.get_parent()
	if any and clip.size.x <= 0:
		clip.size = Vector2(0.001, 0.001)  # nothing visible, but still "clipped"
	return clip


func _clipped_away(c: Control) -> bool:
	var up := c.get_parent()
	while up:
		if up is ScrollContainer or (up is Control and (up as Control).clip_contents):
			return true
		up = up.get_parent()
	return false


func _text_cut(c: Control) -> Dictionary:
	if c is Label:
		var l := c as Label
		if l.text.is_empty() or l.autowrap_mode != TextServer.AUTOWRAP_OFF:
			return {}
		var font := l.get_theme_font("font")
		if font == null:
			return {}
		var need := 0.0
		for line in l.text.split("\n"):
			need = maxf(need, font.get_string_size(line, HORIZONTAL_ALIGNMENT_LEFT, -1, l.get_theme_font_size("font_size")).x)
		if need > l.size.x + 1 and (l.clip_text or l.text_overrun_behavior != TextServer.OVERRUN_NO_TRIMMING):
			return {"kind": "text_cut", "text": l.text.substr(0, 120), "needs_px": roundi(need), "has_px": roundi(l.size.x)}
		if need > l.size.x + 1:
			return _overflow(l, l.text, need, l.horizontal_alignment)
		if l.autowrap_mode == TextServer.AUTOWRAP_OFF:
			return _cut_by_parent(l, l.text, need, l.horizontal_alignment)
	elif c is Button and not (c as Button).text.is_empty():
		var b := c as Button
		if b.autowrap_mode != TextServer.AUTOWRAP_OFF:
			return {}
		var font := b.get_theme_font("font")
		if font == null:
			return {}
		var need := font.get_string_size(b.text, HORIZONTAL_ALIGNMENT_LEFT, -1, b.get_theme_font_size("font_size")).x
		var icon_w := b.icon.get_width() if b.icon and not b.expand_icon else 0
		if need + icon_w > b.size.x - 2 and (b.clip_text or b.text_overrun_behavior != TextServer.OVERRUN_NO_TRIMMING):
			return {"kind": "text_cut", "text": b.text.substr(0, 120), "needs_px": roundi(need + icon_w), "has_px": roundi(b.size.x)}
		if need + icon_w > b.size.x + 1:
			return _overflow(b, b.text, need + icon_w, b.alignment)
	return {}


## Text that fits its own box, but the box runs past a clipping parent (a
## list or panel with clip_contents) and the words reach the hidden part.
func _cut_by_parent(c: Control, text: String, need: float, align: int) -> Dictionary:
	var clip := _clip_rect(c)
	if clip.size.x <= 0:
		return {}
	var r := _screen_rect(c)
	var ink := Rect2(r.position, Vector2(need, r.size.y))
	if align == HORIZONTAL_ALIGNMENT_CENTER:
		ink.position.x = r.get_center().x - need / 2.0
	elif align == HORIZONTAL_ALIGNMENT_RIGHT:
		ink.position.x = r.end.x - need
	if not clip.intersects(ink) or (ink.position.x >= clip.position.x - 0.5 and ink.end.x <= clip.end.x + 0.5):
		return {}
	return {"kind": "text_clipped", "text": text.substr(0, 120), "needs_px": roundi(need),
		"visible_px": roundi(maxf(0.0, minf(ink.end.x, clip.end.x) - maxf(ink.position.x, clip.position.x))),
		"ink_rect": _rect_list(ink), "clip_rect": _rect_list(clip)}


## Text wider than its own box with nothing trimming it: it is drawn past the
## box. Worth knowing when that runs into a clipping parent (a scroll list cuts
## it off), off the screen, or just over its neighbours.
func _overflow(c: Control, text: String, need: float, align: int) -> Dictionary:
	var r := _screen_rect(c)
	var ink := Rect2(r.position, Vector2(need, r.size.y))
	if align == HORIZONTAL_ALIGNMENT_CENTER:
		ink.position.x = r.get_center().x - need / 2.0
	elif align == HORIZONTAL_ALIGNMENT_RIGHT:
		ink.position.x = r.end.x - need
	var out := {"kind": "text_overflow", "text": text.substr(0, 120), "needs_px": roundi(need), "has_px": roundi(r.size.x),
		"ink_rect": _rect_list(ink)}
	var up := c.get_parent()
	while up:
		if up is Control and ((up as Control).clip_contents or up is ScrollContainer):
			var clip := _screen_rect(up as Control)
			if not clip.grow(0.5).encloses(ink):
				out["cut_by"] = str(up.get_path())
				out["visible_px"] = roundi(maxf(0.0, minf(ink.end.x, clip.end.x) - maxf(ink.position.x, clip.position.x)))
			break
		up = up.get_parent()
	if not get_viewport().get_visible_rect().grow(0.5).encloses(ink):
		out["past_viewport"] = true
	return out


# ------------------------------------------------------------ scene / nodes

func _scene_tree(params: Dictionary) -> Dictionary:
	var max_depth := clampi(int(params.get("max_depth", 6)), 1, 12)
	var max_nodes := clampi(int(params.get("max_nodes", 300)), 1, 2000)
	_tree_count = 0
	var root_node: Node = null
	var root_path := str(params.get("root", ""))
	if not root_path.is_empty():
		root_node = _resolve(root_path)
		if root_node == null:
			return {"error": "root not found: '%s'." % root_path, "code": "NODE_NOT_FOUND"}
	else:
		root_node = get_tree().current_scene
		if root_node == null:
			root_node = get_tree().root
	var visible_only := bool(params.get("visible_only", false))
	return {
		"tree": _tree_node(root_node, 0, max_depth, max_nodes, visible_only),
		"node_count": _tree_count,
		"truncated": _tree_count >= max_nodes,
	}


func _tree_node(node: Node, depth: int, max_depth: int, max_nodes: int, visible_only: bool) -> Dictionary:
	_tree_count += 1
	var entry := {
		"name": node.name,
		"type": node.get_class(),
		"path": str(node.get_path()),
	}
	var t: Variant = _node_text(node)
	if t != null and not str(t).is_empty():
		entry["text"] = str(t).substr(0, 80)
	if node is CanvasItem and not (node as CanvasItem).visible:
		entry["hidden"] = true
	if depth < max_depth and _tree_count < max_nodes:
		var children: Array = []
		for child in node.get_children():
			if _tree_count >= max_nodes:
				break
			if child == self:
				continue
			if visible_only and child is CanvasItem and not (child as CanvasItem).visible:
				continue
			children.append(_tree_node(child, depth + 1, max_depth, max_nodes, visible_only))
		if not children.is_empty():
			entry["children"] = children
	elif node.get_child_count() > 0:
		entry["child_count"] = node.get_child_count()
	return entry


func _node_state(path: String, properties: Variant) -> Dictionary:
	var node := _resolve(path)
	if node == null:
		return _fail("Node not found: '%s'. Use scene_tree or find_nodes to see valid paths." % path, "NODE_NOT_FOUND")
	var result := _describe(node)
	var props := {}
	if typeof(properties) == TYPE_ARRAY:
		for prop in properties:
			var prop_name := str(prop)
			# get() on a missing property errors in debug; check the list first.
			props[prop_name] = _serialize(node.get(prop_name), 0) if _has_property(node, prop_name) else "<no such property>"
	result["properties"] = props
	return _ok(result)


# ----------------------------------------------------- game-side hooks

func _debug_node() -> Node:
	return get_tree().get_first_node_in_group("mcp_debug")


## The game's own state summary from mcp_get_state(); key picks one dotted
## path out of it (e.g. "save.gold") so the answer stays small.
func _game_state(params: Dictionary) -> Dictionary:
	var node := _debug_node()
	if node == null or not node.has_method("mcp_get_state"):
		return _fail("game state not implemented: add a node to group 'mcp_debug' with func mcp_get_state() -> Dictionary. See README example.", "NOT_IMPLEMENTED")
	var state: Variant = node.call("mcp_get_state")
	if typeof(state) != TYPE_DICTIONARY:
		return _fail("mcp_get_state() must return a Dictionary, got %s." % type_string(typeof(state)), "GAME_ERROR")
	var key := str(params.get("key", ""))
	if not key.is_empty():
		return _ok({"key": key, "value": _serialize(_dig(state, key), 0)})
	return _ok(_serialize(state, 0))


func _advance_offline(seconds: float) -> Dictionary:
	if seconds < 0.0 or seconds > MAX_OFFLINE_SECONDS:
		return _fail("seconds out of range [0, 604800] (max 7 days).")
	var node := _debug_node()
	if node == null or not node.has_method("mcp_advance_offline"):
		return _fail("advance_offline not implemented: add func mcp_advance_offline(seconds: float) to the 'mcp_debug' node. See README example.", "NOT_IMPLEMENTED")
	var outcome: Variant = node.call("mcp_advance_offline", seconds)
	return _ok({"advanced_seconds": seconds, "result": _serialize(outcome, 0)})


## Run one of the game's own debug commands: mcp_command(name, args) on the
## 'mcp_debug' node. The game decides which names exist (and should refuse
## the rest); the bridge only forwards. May be a coroutine.
func _game_command(name: String, args: Variant) -> Dictionary:
	var node := _debug_node()
	if node == null or not node.has_method("mcp_command"):
		return _fail("game_command not implemented: add func mcp_command(name: String, args: Dictionary) to the 'mcp_debug' node. See README.", "NOT_IMPLEMENTED")
	if typeof(args) != TYPE_DICTIONARY:
		return _fail("args must be an object.")
	var outcome: Variant = await node.call("mcp_command", name, args)
	if outcome is Dictionary and (outcome as Dictionary).has("error") and (outcome as Dictionary).size() == 1:
		return _fail(str(outcome["error"]), "GAME_ERROR")
	return _ok({"command": name, "result": _serialize(outcome, 0)})


func _engine_log_read(params: Dictionary) -> Dictionary:
	if _engine_log == null:
		return _fail("Engine log capture needs Godot 4.5+ (OS.add_logger). Read the Godot console instead, or start the game with launch_game and use game_output.", "UNSUPPORTED")
	var levels: Array = []
	for l in params.get("levels", []):
		levels.append(str(l))
	var limit := clampi(int(params.get("limit", 50)), 1, 500)
	return _ok(_engine_log.read(int(params.get("since_id", 0)), levels, str(params.get("contains", "")), limit))


## Convert a Variant into JSON-safe data with depth/size caps.
func _serialize(value: Variant, depth: int) -> Variant:
	if depth > 6:
		return "<max depth>"
	match typeof(value):
		TYPE_NIL, TYPE_BOOL, TYPE_INT, TYPE_STRING:
			return value
		TYPE_FLOAT:
			if is_nan(value) or is_inf(value):
				return str(value)
			return value
		TYPE_STRING_NAME, TYPE_NODE_PATH:
			return str(value)
		TYPE_VECTOR2, TYPE_VECTOR2I:
			return [value.x, value.y]
		TYPE_VECTOR3, TYPE_VECTOR3I:
			return [value.x, value.y, value.z]
		TYPE_RECT2, TYPE_RECT2I:
			return [value.position.x, value.position.y, value.size.x, value.size.y]
		TYPE_COLOR:
			return [value.r, value.g, value.b, value.a]
		TYPE_ARRAY, TYPE_PACKED_STRING_ARRAY, TYPE_PACKED_INT32_ARRAY, TYPE_PACKED_INT64_ARRAY, \
				TYPE_PACKED_FLOAT32_ARRAY, TYPE_PACKED_FLOAT64_ARRAY:
			var out: Array = []
			for i in mini(value.size(), 100):
				out.append(_serialize(value[i], depth + 1))
			if value.size() > 100:
				out.append("<%d more>" % (value.size() - 100))
			return out
		TYPE_DICTIONARY:
			var out := {}
			var count := 0
			for key in value.keys():
				if count >= 100:
					out["<more>"] = "%d more keys" % (value.size() - 100)
					break
				out[str(key)] = _serialize(value[key], depth + 1)
				count += 1
			return out
		TYPE_OBJECT:
			if value == null or not is_instance_valid(value):
				return null
			if value is Node:
				return "<%s %s>" % [value.get_class(), value.get_path()]
			return "<%s>" % value.get_class()
		_:
			return str(value)
