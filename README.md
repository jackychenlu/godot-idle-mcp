<div align="center">

<h1>godot-idle-mcp 🎮🤖</h1>

<p align="center">
  <img src="https://img.shields.io/badge/godot-4.5%2B-478cbf?style=for-the-badge" alt="godot: 4.5+">
  <img src="https://img.shields.io/badge/python-3.9%2B-3776ab?style=for-the-badge" alt="python: 3.9+">
  <img src="https://img.shields.io/badge/%E5%B7%A5%E5%85%B7-29%20%E5%80%8B-6f42c1?style=for-the-badge" alt="工具: 29 個">
  <img src="https://img.shields.io/badge/%E7%9B%B8%E4%BE%9D%E5%A5%97%E4%BB%B6-%E6%B2%92%E6%9C%89-2c7a4b?style=for-the-badge" alt="相依套件: 沒有">
  <img src="https://img.shields.io/badge/%E6%8E%88%E6%AC%8A-MIT-30363d?style=for-the-badge" alt="授權: MIT">
</p>

讓 AI agent <b>實際「玩」你的 Godot 遊戲</b>來測試：<br>
看畫面、照字找按鈕點、打中文、按住方向鍵走路、抓引擎錯誤。

<br>

![agent 用這些工具開啟倖存者小遊戲，打到升級畫面時拍的截圖](docs/images/playing.png)

</div>

也能自己開關遊戲、同時開兩個客戶端測多人、比對截圖、量卡不卡，還能把試玩過程存成不需要 agent 就能重跑的測試。原本為放置遊戲做的離線收益模擬也保留。

> **English summary:** An original MCP server + Godot debug bridge for AI play-testing. Python 3 stdlib only (zero dependencies), Godot 4.5+ addon (4.7 tested), localhost-only TCP with token auth (the server checks an HMAC proof before it sends the token), fixed error codes, debug builds only, no eval. 29 tools: find/click nodes by visible text (plus game-declared hotspots for custom-drawn UI), dropdown picks, Unicode typing, input actions with hold, wait_for conditions, engine error capture, UI audit, screenshot baselines + diffs, frame-time measurements, several steps in one call, playthroughs you can save and replay as tests without an agent, game-defined state and commands, and launching/stopping several game instances. MIT licensed.

## 功能特色 🎯

- [x] **照玩家看到的字找按鈕**，不用寫座標，中文也可以
- [x] **等條件成立再繼續**，不用猜要睡幾秒
- [x] **引擎一出錯就知道**：每一步之後都會附上新的錯誤
- [x] **檢查畫面**：字被切掉、按鈕跑出畫面、互相蓋住
- [x] **截圖比對和效能**：畫面變了多少、每幀花多少時間
- [x] **存成測試**：試玩過程可以在 CI 重跑，不需要 agent
- [x] **同時開多個遊戲**，測組隊和多人
- [x] **權限邊界清楚**：只在本機、只在 debug build、不能執行任意程式碼

## 它看得到什麼 📺

這是測試用的小遊戲。`type_text` 打了「小柴」，`click` 按了兩次「加一」；`ui_audit` 會指出右邊被蓋住的按鈕和下面被切掉的字：

![測試專案的畫面：輸入框裡是「小柴」，計數是 2，右邊有被蓋住的按鈕和被切掉的文字](docs/images/fixture.png)

兩張圖都是用這個工具的 `screenshot` 在 Godot 4.7.1 拍的。

## 環境需求 📦

| 需要 | 用途 |
| :-- | :-- |
| Godot 4.5 以上 | 執行遊戲。4.0–4.4 也能用，但抓不到引擎錯誤；測過的是 4.7 |
| Python 3.9 以上 | 執行 MCP 伺服器，不用 `pip install` |
| Claude Code、Codex 或其他 MCP 客戶端 | 操作遊戲的 agent。重跑存好的測試時不需要 |
| `xvfb` | 只有沒有螢幕的機器才需要 |

## 運作方式 🧭

```mermaid
flowchart TD
    A["AI agent<br>Claude Code、Codex …"] <-->|"MCP over stdio"| S["server/godot_idle_mcp.py<br>Python 標準函式庫"]
    S -->|"launch_game<br>開啟、關閉、收輸出"| G["你的遊戲"]
    S <-->|"TCP 127.0.0.1<br>token 認證"| B["bridge.gd<br>autoload，只在 debug build"]
    B --- G
    L["log_capture.gd<br>抓引擎錯誤"] --- G
    L --> B
    D["mcp_debug<br>遊戲自己提供的<br>狀態和指令（選用）"] --- G
    S --> F["artifacts 資料夾<br>截圖、測試檔"]
```

bridge 只在本機、只在 debug build 啟動。伺服器會先確認對方知道 token，才把 token 送出去。

## 安裝 🚀

### 1. Godot 端（每個遊戲專案一次）

1. 把 `addons/godot_idle_mcp/` 整個資料夾複製到你的專案 `addons/` 底下。
2. Godot 編輯器 → Project → Project Settings → Plugins → 啟用 **Godot Idle MCP Bridge**。啟用會自動把 bridge 加成 autoload（`GodotIdleMcpBridge`）。
   - 不想用 plugin 也可以：手動在 Autoload 分頁新增 `res://addons/godot_idle_mcp/bridge.gd`，名稱隨意。
3. Token：
   - 用 `launch_game` 讓 MCP server 幫你開遊戲時，**不用設**，server 每次自動產生一組並傳給遊戲。
   - 自己開遊戲（編輯器 F5）時：啟動前設環境變數 `GODOT_IDLE_MCP_TOKEN=<一長串隨機字串>`，或專案設定 `godot_idle_mcp/token`（**不要把真 token commit 進公開 repo**）。
4. 用 debug 方式跑遊戲。主控台印 `[godot-idle-mcp] bridge listening on 127.0.0.1:6510` 就成功。沒 token 時 bridge 拒絕啟動；release build 永遠不啟動。
5. （選用）圖片按鈕沒有文字時，可以 `set_meta("mcp_text", "背包")` 讓 agent 用字找得到；或在專案設定 `godot_idle_mcp/text_metas` 列出你專案已經在用的 meta 名稱（例如 `PackedStringArray("words")`）。沒有字的按鈕也會比對 `tooltip_text`。

改 port：環境變數 `GODOT_IDLE_MCP_PORT` 或專案設定 `godot_idle_mcp/port`。

### 2. MCP client 端

Claude Code（專案根目錄 `.mcp.json`），讓 server 自己開遊戲：

```json
{
  "mcpServers": {
    "godot": {
      "command": "python3",
      "args": ["/path/to/godot-idle-mcp/server/godot_idle_mcp.py"],
      "env": {
        "GODOT_BIN": "/path/to/Godot_v4.7.1-stable_linux.x86_64",
        "GODOT_PROJECT": "/path/to/your/game",
        "GODOT_IDLE_MCP_ARTIFACTS": "/path/to/your/game/.mcp-artifacts"
      }
    }
  }
}
```

沒有螢幕的機器（CI、雲端）：加 `"GODOT_IDLE_MCP_WRAPPER": "xvfb-run -a -s '-screen 0 1920x1200x24'"`，必要時 `"GODOT_IDLE_MCP_GODOT_ARGS": "--rendering-driver opengl3"`。

自己開遊戲（不用 launch_game）時改設 `GODOT_IDLE_MCP_TOKEN`（跟遊戲端相同）與 `GODOT_IDLE_MCP_PORT`；多個自己開的客戶端用 `GODOT_IDLE_MCP_INSTANCES="leader=6511,member=6512"`。

Codex（`~/.codex/config.toml`）：

```toml
[mcp_servers.godot]
command = "python3"
args = ["/path/to/godot-idle-mcp/server/godot_idle_mcp.py"]
env = { GODOT_BIN = "/path/to/godot", GODOT_PROJECT = "/path/to/your/game" }
```

需求：Python 3.9+，不需要 pip install 任何東西。Godot 4.5+（引擎錯誤擷取用到 4.5 的 `Logger`；4.0–4.4 其他工具照常可用）。

## 工具清單（29 個） 🧰

**開關遊戲**

| 工具 | 用途 |
|---|---|
| `launch_game(args, instance, resolution, clean_user_data, headless, background)` | 用 `GODOT_BIN` 開 `GODOT_PROJECT`，等 bridge 回應才返回。`args` 放在 `--` 後面（遊戲自己的參數，如 `--server=...`）。`instance` 可同時開多個（例如 leader / member 測組隊）。`clean_user_data` 用空的 `user://`，不會帶到上次記住的帳號、設定、存檔。`background` 把視窗開在螢幕外（照常繪製，截圖與輸入都能用，不擋使用者桌面；環境變數 `GODOT_IDLE_MCP_BACKGROUND=1` 設為預設） |
| `stop_game(instance)` | 關掉並回傳最後輸出 |
| `game_output(instance, contains, since_line)` | 遊戲主控台輸出（含啟動時的錯誤、遊戲自己的 print） |

**看**

| 工具 | 用途 |
|---|---|
| `game_info` | 版本、場景、viewport／視窗大小與縮放、FPS、暫停、焦點／游標下的控制項、專案的 Input Map 動作、autoload、遊戲提供的指令 |
| `screenshot(region, max_width, save_as, full_resolution, scale)` | 截圖。**圖片像素 = 點擊座標**，遊戲有縮放（手機版放大 2 倍等）時也一樣。`region` 裁切時回應會說要加回多少座標；`scale` 2–4 倍放大（最近鄰）看清楚小字。`save_as` 存到 artifacts 資料夾，可用中文檔名 |
| `screenshot_compare(baseline, threshold, max_changed_ratio, update_baseline)` | 視覺回歸：跟基準圖比，回報變動比例與範圍，存紅色標示的差異圖 |
| `find_nodes(text_match, name, type, group, root, interactive_only)` | 照玩家看到的字（按鈕、標籤、輸入框提示字、tooltip）、名稱、型別找節點，回傳路徑、文字、範圍與中心座標。整棵樹都搜，包含 autoload 裡的 UI，也包含遊戲宣告的熱區（自己畫的分頁列、地圖上的 NPC，見下面 `mcp_get_hotspots`）。圖片按鈕附貼圖檔名；被捲動清單切掉的節點標 `clipped` |
| `scene_tree(root, visible_only)` / `node_state(path, properties)` | 場景樹與節點屬性（唯讀） |
| `ui_audit(root)` | 檢查畫面上看得到的問題：字被框切掉（`text_cut`）、字比自己的框長而畫到框外（`text_overflow`）、字被外層清單／面板切掉（`text_clipped`）、按鈕或輸入框跑出畫面、按鈕互相蓋住、大小為 0 的可點控制項 |
| `performance(ms, wait, max_p95_ms)` | 遊戲順不順：FPS、每幀時間（平均／p50／p95／p99／最慢）、比中位數慢兩倍以上的幀數、draw call、節點／物件／記憶體數量與這段期間增加多少（找洩漏）。預設量接下來 3 秒；`wait=false` 改看剛剛過去的時間，例如打完一場之後。`max_p95_ms` 會多回傳 `passed`。有開 vsync 或 FPS 上限時，每幀時間不會低於上限 |
| `game_state(key)` | 遊戲自己提供的狀態摘要（`mcp_get_state()`），`key` 取其中一項，如 `char.level` |
| `engine_log(levels, contains, since_id)` | 遊戲內擷取的 SCRIPT ERROR、push_error、push_warning、print，附腳本位置 |

**操作**

| 工具 | 用途 |
|---|---|
| `click(text_match / path …)` | 照字或路徑找到就點中心，用真的滑鼠事件。藏起來、停用、在畫面外會直接報錯；點下去時游標下是別的控制項會警告（被蓋住、z-order、mouse_filter 問題） |
| `tap(x, y)` / `swipe(...)` | 用座標點、拖。`touch=true` 改送觸控事件（手機 UI），`hold_ms` 長按 |
| `select_option(item / item_index, text_match / path)` | 下拉選單（OptionButton）選一項，像玩家選一樣觸發 `item_selected`；彈出的選單是另一個視窗，點座標不可靠，用這個。回傳所有選項 |
| `type_text(text, text_match / path, clear, submit)` | 輸入任何文字（中文名字也可以）到指定欄位或目前焦點 |
| `key(name, modifiers, hold_ms)` | 按鍵，可加 ctrl/shift/alt，可長按 |
| `action(name, hold_ms)` | 按住專案 Input Map 的動作（例如 `move_left` 900 毫秒走路），輪詢 `Input.is_action_pressed` 的程式也吃得到 |
| `wait_for(...)` | 等條件成立再繼續，不用猜要睡幾秒：節點出現／消失／可按、屬性等於某值或改變、場景切換、`game_state` 的某項等於某值或改變、引擎 log 出現某字，或單純等幾幀／幾毫秒。最多 120 秒 |
| `game_command(name, args)` | 執行遊戲自己開放的除錯指令（`mcp_command()`），由遊戲決定有哪些 |
| `set_time_scale(scale)` / `set_paused(paused)` | 快轉、慢放、暫停（bridge 暫停時照常回應） |
| `idle_state` / `advance_offline(seconds)` | 放置遊戲用：狀態（同 `game_state`）、模擬離線收益，最多 7 天 |
| `run_steps(steps / play, save_as, …)` | 一次跑很多步，遇到第一個失敗就停，見下一節 |
| `ping` / `recent_logs` | bridge 活著沒、bridge 自己的事件紀錄 |

每次工具呼叫後，若遊戲裡出現新的引擎錯誤，回應最後會附一行「⚠ N new engine error(s)」，agent 不用另外去看主控台就知道剛剛那步把遊戲弄壞了。

故意不做的：`call_method`、任意程式碼執行、讀寫遊戲裡的檔案。agent 能做的就是上面這張表，加上你在遊戲端寫好的 `mcp_debug` 介面——權限邊界清楚。

## 一次跑很多步，存成可以重跑的測試 🔁

`run_steps` 把一串工具呼叫一次跑完，少掉來回等待：

```json
{"steps": [
  {"tool": "click", "args": {"text_match": "開始遊戲"}},
  {"tool": "type_text", "args": {"name": "PasswordField", "text": "${PLAY_PASSWORD}"}},
  {"tool": "wait_for", "args": {"state_key": "screen", "equals": "town"}},
  {"tool": "screenshot_compare", "args": {"baseline": "town"}}
], "save_as": "login"}
```

- 要找節點的步驟會等它出現，最多 `step_timeout_ms`（預設 5000）。
- 工具報錯、`screenshot_compare` 或 `performance` 沒通過、遊戲出現新的引擎錯誤，都算失敗並停在那一步。遊戲本來就會印錯誤時加 `"fail_on_engine_errors": false`。
- 全部通過才會存檔，存在 artifacts 資料夾的 `login.play.json`；`run_steps(play="login")` 再跑一次。
- 密碼寫成 `${PLAY_名稱}`，執行時從環境變數讀，不會寫進檔案。只認 `PLAY_` 開頭的變數，其他環境變數讀不到。

存下來的檔案可以 commit 進遊戲專案，之後不需要 agent 就能重跑，CI 也能用：

```bash
GODOT_BIN=/path/to/godot GODOT_PROJECT=/path/to/your/game PLAY_PASSWORD=... \
python3 server/godot_idle_mcp.py --play tests/login.play.json tests/shop.play.json
```

每個檔案都用空的 `user://` 開一個新遊戲（檔案裡自己有 `launch_game` 就照它的），印出每一步的結果。結束碼 `0` 全部通過、`1` 有失敗、`2` 檔案讀不了。截圖基準圖要跟著放在 `GODOT_IDLE_MCP_ARTIFACTS`：沒有基準圖時，`screenshot_compare` 會把這次的畫面存成基準並算通過，不想這樣就在那一步加 `"update_baseline": "never"`。

## 遊戲端介面：mcp_debug 🔌

在 autoload 或主場景放一個節點，加入 group `mcp_debug`，實作需要的方法（都可選）：

| 方法 | 給哪個工具 |
|---|---|
| `mcp_get_state() -> Dictionary` | `game_state`、`idle_state`、`wait_for(state_key=...)` |
| `mcp_get_hotspots() -> Array` | 沒有 Control 的可點東西：`[{text, rect: [x, y, w, h], id?, kind?}]`（viewport 座標）。`find_nodes`／`click`／`wait_for` 會把它們當成 `type: "Hotspot"`、路徑 `hotspot:<id>` 的節點 |
| `mcp_list_commands() -> Array` | `game_info.game_commands`（讓 agent 知道有哪些指令） |
| `mcp_command(name, args) -> Variant` | `game_command`，可以是 coroutine（等伺服器回應再回傳）；回傳只有 `{"error": "..."}` 時當成失敗 |
| `mcp_advance_offline(seconds) -> Dictionary` | `advance_offline` |

範例：

- `examples/rpg_mcp_debug_example.gd` — 畫面制／線上 RPG：目前畫面、登入、開著的視窗、金幣、同城玩家數；指令開視窗、送伺服器動作。
- `examples/mcp_debug_example.gd` — 放置遊戲：貨幣、每秒收益、離線收益。

`mcp_get_state` 放「agent 要等的東西」最有用，例如 `screen`、`busy`（請求進行中）、`open_windows`。agent 就能寫 `wait_for(state_key="screen", equals="town")`，而不是猜要等幾秒。

## 典型流程（agent 會這樣用） 📋

```text
launch_game(args=["--server=http://127.0.0.1:8080"], resolution="1024x576", clean_user_data=true, background=true)
wait_for(text_match="Login", exact=true)
type_text(text_match="ID", text="tester01")
type_text(type="LineEdit", index=1, text="secret1")   # 密碼欄（secret）回報時一律遮成 •
click(text_match="Register")
wait_for(state_key="screen", equals="chars", timeout_ms=30000)
click(text_match="New character")
click(text_match="Knight")                 # 圖片按鈕：比對 tooltip
type_text(text_match="Name", text="Tester")
click(text_match="OK", exact=true)
wait_for(state_key="screen", equals="town")
action(name="move_right", hold_ms=1200)
screenshot(save_as="town")                 # 圖片像素就是點擊座標
ui_audit()                                 # 字被切掉、按鈕跑出畫面、互相蓋住
engine_log(levels=["error","script"])
launch_game(instance="member", ...)        # 第二個客戶端測多人
```

## 試玩測試的 skill 🎓

[`skills/playtest/SKILL.md`](skills/playtest/SKILL.md) 教 agent 怎麼用這些工具測遊戲：操作、等待、斷言，引擎錯誤一律算失敗，並分清楚哪些真的跑過。Claude Code 的安裝方式是把資料夾複製到遊戲專案：

```bash
mkdir -p .claude/skills
cp -r /path/to/godot-idle-mcp/skills/playtest .claude/skills/godot-playtest
```

## 安全 🔒

localhost only、token 必填、送 token 前先驗證對方（HMAC，見 SECURITY.md）、debug build only、無 eval、參數雙邊驗證、訊息大小與連線時間上限。`launch_game` 只會開設定好的 `GODOT_BIN` 與 `GODOT_PROJECT`，agent 給的參數一律放在 `--` 之後（只有遊戲讀得到）。截圖只寫進 artifacts 資料夾，檔名不能含路徑。威脅模型與使用規則見 [SECURITY.md](SECURITY.md)。**不要在 release build 啟用，不要把 port 對外開。**

## 錯誤碼 🚦

工具出錯時，回應文字以固定的錯誤碼開頭（例如 `NODE_NOT_FOUND: Node not found: ...`），同時放在 `structuredContent.error`：`{"code", "message", "next"}`。`next` 是通常有幫助的下一個工具（例如 `find_nodes`），沒有就省略。agent 可以照錯誤碼分支，不用解析文字。

| 錯誤碼 | 意思 |
|---|---|
| `BAD_REQUEST` | 參數不對或超出範圍（伺服器端驗證失敗時不會送到遊戲） |
| `UNKNOWN_TOOL` / `UNKNOWN_METHOD` | 沒有這個工具／bridge 不認得這個方法 |
| `NOT_CONFIGURED` | 缺設定：token、`GODOT_PROJECT`、`GODOT_BIN` 開不起來 |
| `INSTANCE_NOT_FOUND` | 沒有這個 instance |
| `FILE_NOT_FOUND` / `BAD_IMAGE` | artifacts 裡沒有這張圖／圖檔讀不了 |
| `CONNECTION_FAILED` | 連不上 bridge（遊戲沒開、沒啟用外掛） |
| `BRIDGE_TIMEOUT` | bridge 沒在時限內回應（遊戲可能卡住） |
| `BRIDGE_UNVERIFIED` | port 上的程式證明不了它知道 token：token 不一致、bridge 早於 0.4.0，或別的程式佔了 port。token 沒有送出 |
| `AUTH_FAILED` | bridge 拒絕 token |
| `GAME_EXITED` | `launch_game` 開的遊戲已經結束（附結束碼與最後的錯誤） |
| `NODE_NOT_FOUND` | 找不到節點、熱區或根節點，或 `index` 超出範圍 |
| `ITEM_NOT_FOUND` | 下拉選單沒有這一項 |
| `WRONG_TYPE` | 節點型別不對（例如不是 Control、不是 OptionButton） |
| `NOT_VISIBLE` / `DISABLED` | 看不到／停用中 |
| `OUT_OF_VIEW` | 在畫面外，或被切掉且所在清單捲不到 |
| `NO_FOCUS` | 沒有控制項有鍵盤焦點 |
| `UNKNOWN_INPUT` | 不認得的按鍵、修飾鍵或 Input Map 動作 |
| `TIMEOUT` | `wait_for` 等不到條件成立 |
| `STEP_FAILED` | `run_steps` 的某一步跑完了但結果不對：畫面不同、太慢、出現引擎錯誤 |
| `RENDER_FAILED` | 截圖失敗（沒有 renderer） |
| `NOT_IMPLEMENTED` | 遊戲沒實作對應的 `mcp_debug` 方法 |
| `UNSUPPORTED` | 這個 Godot 版本不支援（例如引擎 log 需要 4.5+） |
| `GAME_ERROR` | 遊戲自己的 `mcp_debug` 方法回報錯誤或回傳型別不對 |
| `BRIDGE_ERROR` | 舊版 bridge 回的錯誤，沒有錯誤碼 |

## 常見問題 🤔

### ❓ `CONNECTION_FAILED`，連不上遊戲

遊戲沒開，或外掛沒啟用。看遊戲主控台有沒有 `bridge listening on 127.0.0.1:6510`。沒有 token 時 bridge 不會啟動。

### ❓ `BRIDGE_UNVERIFIED`

遊戲端和伺服器端的 token 不一樣，或別的程式佔了那個 port。最簡單的方式是改用 `launch_game`，token 會自動產生。

### ❓ `find_nodes` 找不到我自己畫的按鈕

用 `_draw` 畫的按鈕不是節點。請實作 `mcp_get_hotspots()`，或看截圖用 `tap(x, y)`。

### ❓ 會不會留在正式版裡？

release build 永遠不會啟動 bridge。不過還是不要把真的 token commit 進公開 repo。

## 限制 ⚠️

- 自己畫的 UI（一個控制項用 `_draw` 畫出整排按鈕、用 `gui_input` 判斷點哪裡）`find_nodes` 找不到個別按鈕：在 `mcp_debug` 節點實作 `mcp_get_hotspots()` 列出它們的字與範圍，agent 就能照字點；不想實作就只能看截圖用 `tap(x, y)`。
- `wait_for(changed=true)` 跟呼叫當下的值比；如果動作在呼叫前就完成了，請改用 `equals`。
- swipe 的拖曳事件是合成的；若你的 UI 用 `gui_input` 判斷手勢，可能需要實測確認行為一致。
- 一次呼叫一條 TCP 連線，簡單但不適合高頻輪詢；要等東西請用 `wait_for`（在遊戲裡每幀檢查）。
- `set_time_scale` 影響遊戲內時間；用真實時間戳算的離線收益請用 `advance_offline`。

## 開發 🛠️

```bash
python3 -m unittest discover -s tests -v
```

- `tests/test_server.py`：mock bridge 的 MCP 全流程、參數驗證（驗證失敗不會送到遊戲）、新錯誤提示、多 instance、用假的 Godot 測 `launch_game`／`game_output`／`stop_game`、PNG 解碼與比對。
- `tests/test_godot_live.py`：**真的 Godot**。設 `GODOT_BIN` 才跑（沒螢幕再加 `GODOT_IDLE_MCP_WRAPPER` 用 xvfb）。會開 `tests/fixture_project/` 這個小遊戲，測照字點擊、圖片按鈕、被蓋住的按鈕警告、畫面外按鈕、中文輸入、按住動作走路、等待條件與逾時、暫停時 bridge 仍回應、引擎錯誤提示與位置、UI 檢查、非同步遊戲指令、截圖與比對、內容放大 2 倍時座標仍一致。

```bash
GODOT_BIN=/path/to/godot \
GODOT_IDLE_MCP_WRAPPER="xvfb-run -a -s '-screen 0 1280x800x24'" \
GODOT_IDLE_MCP_GODOT_ARGS="--rendering-driver opengl3" \
python3 -m unittest tests.test_godot_live -v
```

CI 在每次 push 到 `main` 和 PR 時跑這兩組測試，第二組用固定版本的 Godot；有任何一項被略過就算失敗。

## 版本與授權 📝

0.4.0，MIT License，見 [LICENSE](LICENSE)。變更紀錄見 [CHANGELOG.md](CHANGELOG.md)。
