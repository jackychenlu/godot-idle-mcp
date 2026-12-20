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
var picked := ""
var tab_hits := 0
## a tab drawn in _draw() of a plain Control: no Button exists for it
const TAB := Rect2(560, 300, 60, 24)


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
	var pw := LineEdit.new()
	pw.name = "PasswordField"
	pw.placeholder_text = "密碼"
	pw.secret = true
	pw.custom_minimum_size = Vector2(200, 30)
	box.add_child(pw)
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
	# a dropdown
	var drop := OptionButton.new()
	drop.name = "Drop"
	for t in ["好友", "好友邀請", "主城玩家"]:
		drop.add_item(t)
	drop.position = Vector2(400, 120)
	drop.size = Vector2(140, 26)
	drop.item_selected.connect(func(i: int) -> void: picked = drop.get_item_text(i))
	ui.add_child(drop)
	# a description that contains a button's word, placed before the button
	var desc := Label.new()
	desc.name = "Desc"
	desc.text = "按下面的建立公會"
	desc.position = Vector2(400, 160)
	ui.add_child(desc)
	var make := Button.new()
	make.name = "Make"
	make.text = "建立公會"
	make.position = Vector2(400, 190)
	make.size = Vector2(100, 26)
	make.pressed.connect(func() -> void: status.text = "建好了")
	ui.add_child(make)
	# a clipping list: a long line runs past it, a button sits below its fold
	var list := ScrollContainer.new()
	list.name = "List"
	list.position = Vector2(400, 230)
	list.size = Vector2(120, 60)
	ui.add_child(list)
	var rows := VBoxContainer.new()
	rows.custom_minimum_size = Vector2(300, 0)
	list.add_child(rows)
	var longline := Label.new()
	longline.name = "LongLine"
	longline.text = "這一行在清單裡太長被清單切掉了"
	rows.add_child(longline)
	var gap := Control.new()
	gap.custom_minimum_size = Vector2(10, 200)
	rows.add_child(gap)
	var below := Button.new()
	below.name = "Below"
	below.text = "在下面"
	below.pressed.connect(func() -> void: status.text = "按到清單下面")
	rows.add_child(below)
	# a list inside a clipping panel: the button fits the list but not the panel
	var outer := Panel.new()
	outer.name = "Outer"
	outer.clip_contents = true
	outer.position = Vector2(560, 230)
	outer.size = Vector2(80, 20)
	ui.add_child(outer)
	var inner := ScrollContainer.new()
	inner.name = "Inner"
	inner.size = Vector2(80, 60)
	outer.add_child(inner)
	var inner_rows := VBoxContainer.new()
	inner.add_child(inner_rows)
	var pad := Control.new()
	pad.custom_minimum_size = Vector2(10, 30)
	inner_rows.add_child(pad)
	var nested := Button.new()
	nested.name = "Nested"
	nested.text = "藏在面板下"
	inner_rows.add_child(nested)
	var tabs := Control.new()
	tabs.name = "Tabs"
	tabs.set_anchors_preset(Control.PRESET_FULL_RECT)
	tabs.mouse_filter = Control.MOUSE_FILTER_PASS
	tabs.draw.connect(func() -> void: tabs.draw_rect(TAB, Color.CORNFLOWER_BLUE))
	tabs.gui_input.connect(func(e: InputEvent) -> void:
		if e is InputEventMouseButton and e.pressed and TAB.has_point(e.position):
			tab_hits += 1)
	ui.add_child(tabs)
	ui.move_child(tabs, 0)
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
