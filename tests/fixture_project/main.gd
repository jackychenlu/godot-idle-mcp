extends Node2D
## A tiny game for the live tests: a name field, a counter button, a
## picture button that only says what it is in a meta, a button hidden under
## a panel, a pause menu, an action-driven walker and a debug node.

var clicks := 0
var walked := 0.0
var name_field: LineEdit
var count_button: Button
var status: Label
var walker: Sprite2D


func _ready() -> void:
	var ui := CanvasLayer.new()
	ui.layer = 5
	add_child(ui)
	var box := VBoxContainer.new()
	box.position = Vector2(20, 20)
	box.size = Vector2(300, 200)
	ui.add_child(box)
	name_field = LineEdit.new()
	name_field.name = "NameField"
	name_field.placeholder_text = "名字"
	name_field.custom_minimum_size = Vector2(200, 30)
	box.add_child(name_field)
	count_button = Button.new()
	count_button.name = "CountButton"
	count_button.text = "加一"
	count_button.pressed.connect(func() -> void:
		clicks += 1
		status.text = "點了 %d 次" % clicks)
	box.add_child(count_button)
	var pic := TextureButton.new()
	pic.name = "PicButton"
	pic.set_meta("words", "背包")
	pic.custom_minimum_size = Vector2(40, 40)
	pic.pressed.connect(func() -> void: status.text = "開背包")
	box.add_child(pic)
	status = Label.new()
	status.name = "Status"
	status.text = "待命"
	box.add_child(status)
	var cut := Label.new()
	cut.name = "CutLabel"
	cut.text = "這一行字太長了會被切掉這一行字太長了會被切掉"
	cut.clip_text = true
	cut.custom_minimum_size = Vector2(80, 20)
	box.add_child(cut)
	# a button with a panel drawn over it: the click lands on the panel
	var hidden := Button.new()
	hidden.name = "Covered"
	hidden.text = "被蓋住"
	hidden.position = Vector2(400, 40)
	hidden.size = Vector2(100, 30)
	ui.add_child(hidden)
	var cover := Panel.new()
	cover.name = "Cover"
	cover.position = Vector2(390, 30)
	cover.size = Vector2(140, 60)
	ui.add_child(cover)
	var off := Button.new()
	off.name = "Offscreen"
	off.text = "看不到"
	off.position = Vector2(620, 340)
	off.size = Vector2(80, 30)
	ui.add_child(off)
	walker = Sprite2D.new()
	walker.name = "Walker"
	walker.position = Vector2(100, 300)
	add_child(walker)
	var debug := Node.new()
	debug.name = "McpDebug"
	debug.set_script(load("res://debug.gd"))
	add_child(debug)


func _process(delta: float) -> void:
	if Input.is_action_pressed("move_right"):
		walker.position.x += 100.0 * delta
		walked += 100.0 * delta


func _unhandled_input(event: InputEvent) -> void:
	if event is InputEventKey and event.pressed and event.keycode == KEY_P:
		get_tree().paused = not get_tree().paused
	if event is InputEventKey and event.pressed and event.keycode == KEY_E:
		push_error("fixture: E pressed")
