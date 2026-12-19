extends Logger
## Captures engine errors, warnings and printed lines into a ring buffer so
## the agent can read SCRIPT ERROR / push_error / push_warning output without
## looking at the Godot console. Registered with OS.add_logger() by the
## bridge (Godot 4.5+). Logger callbacks may run on any thread: every access
## goes through the mutex.

const MAX_ENTRIES := 500
const MAX_TEXT := 2000

var _mutex := Mutex.new()
var _entries: Array = []
var _next_id := 1
var _counts := {"error": 0, "warning": 0, "script": 0, "shader": 0, "print": 0, "stderr": 0}


func _log_error(function: String, file: String, line: int, code: String, rationale: String,
		_editor_notify: bool, error_type: int, script_backtraces: Array[ScriptBacktrace]) -> void:
	var level := "error"
	match error_type:
		Logger.ERROR_TYPE_WARNING: level = "warning"
		Logger.ERROR_TYPE_SCRIPT: level = "script"
		Logger.ERROR_TYPE_SHADER: level = "shader"
	var text := rationale if not rationale.is_empty() else code
	var where := "%s:%d @ %s()" % [file, line, function]
	var stack: Array = []
	for bt in script_backtraces:
		if bt == null:
			continue
		for i in mini(bt.get_frame_count(), 8):
			stack.append("%s:%d @ %s()" % [bt.get_frame_file(i), bt.get_frame_line(i), bt.get_frame_function(i)])
	# push_error()/push_warning() report the C++ helper as the place; the
	# script line that called them is the first script frame.
	if not stack.is_empty() and file.ends_with(".cpp"):
		where = str(stack[0])
	_add(level, text, where, stack)


func _log_message(message: String, error: bool) -> void:
	var text := message.strip_edges(false, true)
	if text.is_empty():
		return
	_add("stderr" if error else "print", text, "", [])


func _add(level: String, text: String, where: String, stack: Array) -> void:
	_mutex.lock()
	_entries.append({
		"id": _next_id,
		"level": level,
		"text": text.substr(0, MAX_TEXT),
		"where": where,
		"stack": stack,
		"ms": Time.get_ticks_msec(),
	})
	_next_id += 1
	_counts[level] = int(_counts.get(level, 0)) + 1
	while _entries.size() > MAX_ENTRIES:
		_entries.pop_front()
	_mutex.unlock()


## Entries newer than since_id, filtered by level (any of levels) and text.
func read(since_id: int, levels: Array, contains: String, limit: int) -> Dictionary:
	_mutex.lock()
	var out: Array = []
	for e in _entries:
		if int(e["id"]) <= since_id:
			continue
		if not levels.is_empty() and not levels.has(e["level"]):
			continue
		if not contains.is_empty() and str(e["text"]).findn(contains) < 0:
			continue
		out.append(e.duplicate(true))
	var last := _next_id - 1
	var counts := _counts.duplicate()
	_mutex.unlock()
	if out.size() > limit:
		out = out.slice(out.size() - limit)
	return {"entries": out, "last_id": last, "counts": counts}


## Count of errors (error + script + shader) seen so far; the server uses it
## to warn the agent about new errors after any tool call.
func error_count() -> int:
	_mutex.lock()
	var n := int(_counts["error"]) + int(_counts["script"]) + int(_counts["shader"])
	_mutex.unlock()
	return n


func last_id() -> int:
	_mutex.lock()
	var n := _next_id - 1
	_mutex.unlock()
	return n
