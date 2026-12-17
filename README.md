# godot-idle-mcp

給 Godot 放置／idle 遊戲的最小版 MCP 除錯工具：讓 AI agent 看得到跑起來的遊戲畫面、點得動 UI、讀得到場景與放置狀態，還能模擬離線收益，不用等真實時間。

> **English summary:** A minimal, original MCP server + Godot debug bridge for idle games. Python 3 stdlib only (zero dependencies), Godot 4.7 addon, localhost-only TCP with token auth, debug builds only, no eval. 12 tools: ping, game_info, screenshot, tap, swipe, key, scene_tree, node_state, set_time_scale, idle_state, advance_offline, recent_logs. MIT licensed.

市面上的通用 Godot MCP 工具動輒兩百個工具，場景編輯、TileMap、3D 動畫對「UI 程式建立、場景極少」的放置遊戲幾乎用不到。這個專案只做放置遊戲真正缺的那一小組：**看畫面、點 UI、讀狀態、跳時間**。

## 架構

```
AI agent (Claude Code / Codex / ...)
    │  MCP over stdio (JSON-RPC)
    ▼
server/godot_idle_mcp.py   ← Python 3 標準函式庫，零相依
    │  TCP 127.0.0.1:6510，token 認證，一次呼叫一條連線
    ▼
addons/godot_idle_mcp/bridge.gd  ← Godot autoload，只在 debug build 啟動
    │
    ▼
你的遊戲（可選實作 mcp_debug 介面）
```

## 安裝

### 1. Godot 端（每個遊戲專案一次）

1. 把 `addons/godot_idle_mcp/` 整個資料夾複製到你的專案 `addons/` 底下。
2. Godot 編輯器 → Project → Project Settings → Plugins → 啟用 **Godot Idle MCP Bridge**。啟用會自動把 bridge 加成 autoload（`GodotIdleMcpBridge`）。
   - 不想用 plugin 也可以：手動在 Autoload 分頁新增 `res://addons/godot_idle_mcp/bridge.gd`，名稱隨意。
3. 設定 token（二選一，環境變數優先）：
   - 環境變數：啟動 Godot 前設 `GODOT_IDLE_MCP_TOKEN=<一長串隨機字串>`
   - 或 Project Settings 新增自訂設定 `godot_idle_mcp/token`（**不要把真 token commit 進公開 repo**）
4. 用 debug 方式跑遊戲（編輯器 F5 即可）。看到主控台印 `[godot-idle-mcp] bridge listening on 127.0.0.1:6510` 就成功。沒設 token 時 bridge 會拒絕啟動並印警告；release build 永遠不啟動。

改 port：環境變數 `GODOT_IDLE_MCP_PORT` 或專案設定 `godot_idle_mcp/port`。

### 2. MCP client 端

Claude Code（專案根目錄 `.mcp.json`）：

```json
{
  "mcpServers": {
    "godot-idle": {
      "command": "python3",
      "args": ["/path/to/godot-idle-mcp/server/godot_idle_mcp.py"],
      "env": {
        "GODOT_IDLE_MCP_TOKEN": "<跟遊戲端相同的 token>",
        "GODOT_IDLE_MCP_PORT": "6510"
      }
    }
  }
}
```

Codex（`~/.codex/config.toml`）：

```toml
[mcp_servers.godot-idle]
command = "python3"
args = ["/path/to/godot-idle-mcp/server/godot_idle_mcp.py"]
env = { GODOT_IDLE_MCP_TOKEN = "<跟遊戲端相同的 token>", GODOT_IDLE_MCP_PORT = "6510" }
```

需求：Python 3.9+，不需要 pip install 任何東西。

## 工具清單（12 個）

| 工具 | 用途 |
|---|---|
| `ping` | 確認 bridge 活著 |
| `game_info` | Godot 版本、目前場景、viewport 尺寸、FPS、time_scale |
| `screenshot` | 擷取遊戲畫面（PNG）。tap/swipe 座標是 viewport 像素，先用 game_info 看尺寸 |
| `tap(x, y)` | 點擊（同時送 touch 與 mouse 事件） |
| `swipe(x1, y1, x2, y2, duration_ms)` | 拖曳／滑動 |
| `key(name)` | 按鍵：enter/escape/space/方向鍵等或單一字母數字 |
| `scene_tree(max_depth, max_nodes)` | 場景樹快照（有深度與節點數上限） |
| `node_state(path, properties)` | 唯讀讀取指定節點的屬性（型別安全序列化） |
| `set_time_scale(scale)` | `Engine.time_scale`，0.05–20，快轉 idle tick |
| `idle_state` | 呼叫遊戲端 `mcp_debug` 節點的 `mcp_get_state()` |
| `advance_offline(seconds)` | 呼叫 `mcp_advance_offline(seconds)` 模擬離線收益，最多 7 天 |
| `recent_logs(limit)` | bridge 事件紀錄（連線、工具呼叫、錯誤） |

故意不做的：`call_method`／任意程式碼執行。agent 能做的事就是上面這張表，加上你自己在遊戲端寫好的 `mcp_debug` 介面——權限邊界清楚，不用維護 allowlist。

## 遊戲端介面：mcp_debug

在主場景（或 autoload）放一個節點，加入 group `mcp_debug`，實作兩個方法。完整範例在 `examples/mcp_debug_example.gd`：

```gdscript
extends Node

func _ready() -> void:
    add_to_group("mcp_debug")

func mcp_get_state() -> Dictionary:
    return {
        "save_version": SaveSystem.SAVE_VERSION,
        "currencies": {"gold": Economy.gold, "gems": Economy.gems},
        "income_per_second": Economy.income_per_second(),
        "prestige_count": Economy.prestige_count,
    }

func mcp_advance_offline(seconds: float) -> Dictionary:
    var gained := Economy.apply_offline(seconds)  # 用你真正的離線計算
    return {"gold_gained": gained}
```

沒實作也沒關係：`idle_state` / `advance_offline` 會明確回報未實作，其他工具照常可用。

給焚訣煉丹爐／天使遠征的接法建議：把 `mcp_debug` 節點掛在主場景根節點底下，`mcp_get_state` 回傳貨幣、每秒收益、存檔版本、離線待領秒數；`mcp_advance_offline` 直接呼叫既有的離線收益計算，讓 agent 能驗證「離線 8 小時收益是否正確」而不必改系統時間。

## 安全

localhost only、token 必填、debug build only、無 eval、參數雙邊驗證、訊息大小與連線時間上限。威脅模型與使用規則見 [SECURITY.md](SECURITY.md)。**不要在 release build 啟用，不要把 port 對外開。**

## 測試

```bash
python3 -m unittest discover -s tests -v
```

14 個測試，含 mock bridge 的 MCP 全流程（initialize / tools/list / tools/call）、token 錯誤、參數驗證、bridge 未連線錯誤訊息、stdio 端到端。

## 限制與未驗證項

- **GDScript bridge 尚未在真實 Godot 引擎實測**（開發環境沒有 Godot binary）：已做人工審查，API 用法依 Godot 4.7 文件。第一次在你的專案跑起來後，請先驗 `ping` → `screenshot` → `tap` 三步。
- `recent_logs` 只記錄 bridge 自己的事件（連線、工具呼叫、錯誤）與遊戲主動呼叫 `log_event()` 的訊息，**不擷取引擎的 error/warning 輸出**。要看 SCRIPT ERROR 仍需看 Godot 主控台，或之後用 `OS.add_logger` 補上。
- 座標是 viewport 像素。若專案用 stretch（例如直式 1080×1920 + canvas_items），截圖尺寸就是 viewport 尺寸，座標對得上；若視窗被縮放，座標仍以 viewport 為準，不受視窗大小影響。
- `set_time_scale` 影響的是遊戲內時間；用真實時間戳算的離線收益不受影響，那條路徑請用 `advance_offline`。
- 一次呼叫一條 TCP 連線，簡單但不適合高頻輪詢；agent 除錯的節奏用綽綽有餘。
- swipe 的拖曳事件是合成的；若你的 UI 用 `gui_input` 判斷手勢，可能需要實測確認行為一致。

## 版本

0.1.0，MIT License。變更紀錄見 [CHANGELOG.md](CHANGELOG.md)。
