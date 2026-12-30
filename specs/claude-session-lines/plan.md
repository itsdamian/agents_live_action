# Plan: 一條線＝一個 Claude Code session（team lead 帶 subagent）

Status: CONFIRMED（2026-12-30 使用者確認，含 S14 專案筆記）

> 對應 `spec.md`（CONFIRMED 2026-12-30）與 `trial.md`（實測結果）。
> 使用者已確認：lead 預設自己判斷要不要派人，每條線另有「鼓勵分工」選項。
> 現有程式以 `93472be`..`fcd746b` 為準：`core/project_pipelines.py`（每條線一個 `PipelineOrchestrator`）、`core/pipeline.py`（佇列、關卡、事件）、`runner/`（唯一能控制 Docker 的服務）、`core/execution/`（工作區、執行指令、報告）。

## Approach

1. **線的外殼不變，只換中間的執行方式。** 現在每條線已經是一個獨立的 `PipelineOrchestrator`，負責佇列、派工、關卡、事件與計數。新增子類別 `SessionOrchestrator`：接到任務後不跑 LangGraph，而是跑一個 session。
2. **金鑰交給新的 `gateway` 服務。** session 只拿到一次性的通行碼，所有對 Claude 的請求都經過 gateway。它負責換上真的金鑰、計費、擋下超額與不允許的請求。
3. **runner 增加「長時間 session」的容器。** 沿用現有的語言映像檔，把 Claude Code 執行檔以唯讀方式掛進去。
4. **後端跟著事件檔走。** session 的輸出寫在容器的狀態空間，後端從上次讀到的位置繼續讀，所以後端重啟時 session 不必中斷。
5. **測試由系統做。** lead 結束後取出檔案，放進現有的斷網沙盒，跑專案設定的指令。
6. **看過差異才寫回。** 差異由後端比對「開始時的副本」和「結束時的檔案」產生，不採用 session 自己的說法。

一張任務的流程：

```
準備副本 → session 工作 → 系統測試 ─通過→ 等你核准 ─可以→ 寫回專案 → 完成
               ↑              │失敗            │重做（帶意見）
               └──────────────┴────────────────┘
```

## Alternatives Considered

- **用 Claude Agent SDK 自己寫 lead**：功能相近，但要多維護一層程式，而且使用者要的就是 Claude Code session。CLI 的事件已足夠。不採用。
- **在現有 LangGraph 流程裡加一種「session 座位」**：改動較小，但 subagent 數量會變動，和固定座位的圖與編制規則互相牽制；重啟恢復也會有兩套狀態。不採用。
- **金鑰直接放進容器，只靠 `--max-budget-usd`**：最簡單，但專案程式讀得到金鑰，而且試驗中 CLI 在接續後會漏算費用。不採用。
- **每種語言另做一個含 Claude Code 的映像檔**：要多維護 9 個、每個多約 350 MB。實測 9 個現有映像檔都能直接執行掛入的同一個執行檔，不需要。
- **直接在主機上執行 `claude`**：會碰到使用者的設定、登入與檔案，違反 spec R4。不採用。

## Architecture / Design Decisions

### S1 線的模式
- `pipelines` 增加 `mode`（`seats`／`session`）與 `session`（JSONB 設定）。現有的線都是 `seats`。
- `ProjectPipelines` 依模式建立 `PipelineOrchestrator` 或 `SessionOrchestrator`。派工規則、待辦、取消、刪線都不改。
- 模式只能在線閒置時變更；有任務進行或等待核准時回 409。
- `POST /pipelines` 沒帶 `mode` 時仍是 `seats`（既有呼叫不變）；**畫面上的新增表單預設選 `session`**，條件不足時改選 `seats` 並說明原因。
- session 線的座位固定為一個保留的 `lead`。`lead` 加入保留字；若專案已有同名的自訂 agent，那個專案不能建立 session 線，並提示改名。

### S2 lead 的指示
- 固定指示放在程式的一個檔案，內容包括：先說明分工、不同 subagent 不改同一個檔、使用任務的語言、測試通過才算完成。
- `delegation`：`auto`（預設，自己判斷）或 `encourage`（各自獨立的部分盡量分給不同人同時做）。兩份文字都經過試驗。
- 依序附上：固定指示、專案的 `CLAUDE.md`（上限 40 KB）、已核准的專案筆記（S14）、可用的測試指令、使用者的額外指示。
- 專案的自訂 agent 以 `--agents` 提供給 lead 選用，帶入名稱、職責、提示詞與模型。

### S3 gateway 服務（新）
- 獨立的小服務，只有它有 `ANTHROPIC_API_KEY`（session 模式用）。舊模式的後端仍照現在的方式使用金鑰，這次不改。
- 兩個 port：session 用的只接受 `POST /v1/messages` 與 `count_tokens`；管理用的要共用密鑰，只給後端。
- 每個 session 一組隨機通行碼，登記時帶入：可用模型、費用上限、同時請求數。中止時立即失效。
- **每個請求檢查**：通行碼有效、模型在選單內、累計費用未達上限、不含伺服器端工具（`web_search`、`web_fetch`、`code_execution`、遠端 MCP）。最後一項很重要：不擋的話，程式可以透過 Claude 的伺服器把資料送出去。
- 從回應的用量計費，依 `x-claude-code-agent-id` 分到每個 subagent。這個標頭由容器提供，可能被偽造，所以只用於顯示；**總額不依賴它**。
- 用量逐筆寫入自己的磁碟空間，重啟後累計不歸零。
- 不記錄請求與回應的內容，也不記錄金鑰。

### S4 費用
- 一張任務的上限預設 $2，包含重做。實際可用額度取「任務上限、專案剩餘、每日剩餘」的最小值；多條線同時跑時由後端持續更新給 gateway。
- 兩道關卡：CLI 的 `--max-budget-usd` 設為剩餘額度的 90%，讓 session 有機會自己收尾；gateway 在 100% 時拒絕新請求。
- **允許的超出量**：達到上限時已經送出的請求會跑完，最多是「同時人數＋1」個。單一請求的輸出上限設為 32,000 tokens。以 Sonnet 5.6、5 個請求全部用滿的極端情況，輸出約多 $1.6；試驗中的實際超出不到 $0.004。
- 因上限停止後，重做時可以一併提高這張任務的上限。
- 價格表仍只有 `usage_tracker.py` 一份，登記時傳給 gateway。要補上快取讀寫，以及 Haiku 5.5 大型請求的價格；**舊模式的計費結果不變**。

### S5 session 容器（runner）
- 和現有沙盒相同的限制：非 root、唯讀根目錄、移除所有 capabilities、`no-new-privileges`、數量上限。資源放寬為 2 CPU、2 GB 記憶體、512 個程序。
- **每個 session 一個獨立的封閉網路**，裡面只有它和 gateway。兩個 session 互相連不到。網路使用 `isolated` 模式（需要較新的 Docker；開發機是 29.8），因為 Linux 的 `internal` 網路仍連得到主機。
- 三個空間：`/work`（專案副本）、`/state`（CLI 的對話與輸出）、`/opt/claude`（唯讀的執行檔）。前兩個在容器消失後保留，任務結束才刪除。
- Claude Code 固定 2.1.358，由一個小映像檔在啟動時放進共用空間；更新版本要改版本號並重跑相容性測試。
- 固定參數由 runner 決定，後端只能傳入允許的欄位：`-p`、`stream-json`、`--forward-subagent-text`、`--setting-sources ""`（連 session 自己家目錄的設定也不讀，否則前一輪可植入 hook）、`--strict-mcp-config`、`--permission-mode bypassPermissions`、`--tools` 只列允許的 9 個工具（`Workflow` 會繞過累計人數）、巢狀深度 1。
- session 留下的檔案一律由用完即丟、斷網、唯讀掛載的小容器讀取，不對 session 容器用 `get_archive`：Docker 讀取期間會鎖住該容器，稀疏檔可鎖數小時。每個 session 各自上鎖，一個出錯不影響其他。
- gateway 先檢查憑證、預算與同時數，才讀請求內容；只放行已知的內容區塊；gateway 與 runner 都有記憶體上限。
- 容器內允許 session 執行任何指令；安全靠容器與網路的限制，不靠指令清單。
- 同時的 session 數有自己的上限（預設 3），不佔用執行站的名額。

### S6 人數上限
- 同時人數：`CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS`。
- 累計人數：唯讀的 hook。試驗發現在啟動前計數會多算，所以改成依「實際啟動過的人數」判斷，並以鎖避免同時啟動時超過。
- 這兩項防止 lead 派太多人。就算容器裡的程式設法繞過，費用上限仍由 gateway 擋住。

### S7 執行、讀取與結束
- 每一輪（第一次、修正、重做）是一次 `claude -p`；後續輪次用 `--resume` 接同一個 session。
- 每一輪是一個容器：輸出就是容器的紀錄，結束碼由 Docker 回報（實作時簡化；session 改不了結束碼，也不需要另外的檔案）。後端透過 runner 從指定位置持續讀取，並把已處理的位置存進資料庫。
- **以程序結束為準**，不看第一個 `result`；成敗同時看 `is_error` 與結束碼。
- 事件檔可能被專案程式竄改，所以只用於顯示與紀錄。測試、差異與費用都來自其他來源。
- 時間上限由 runner 計時，後端中斷時也有效。

### S8 系統測試
- runner 匯出 `/work`，後端套用路徑規則後，放進現有的斷網沙盒執行專案設定的指令，沿用執行站的報告與紀錄。
- 失敗：把報告交回 session，計入 `rework_count`，次數上限沿用 `max_reworks`。
- 環境錯誤（runner 連不上等）：任務失敗並保留修改，不要求 session 修正。
- 專案沒有設定執行環境：跳過，等待核准的畫面標示「沒有經過測試」。
- 使用者要求的重做不計入這個次數，只受費用上限限制。

### S9 差異與寫回
- 開始時的副本與結束時的檔案存在後端專用的空間 `session-data`，session 碰不到。
- 不接受：符號連結、專案外的路徑、`.git/`、`.env*`、`node_modules/` 等現有排除項目，以及**系統自己的檔案**：`tasks.yaml`、`TODO.md`、`execution.yaml`、`agents/`、`deliverables/`、`logs/`。否則 session 可以替自己新增任務或修改測試設定。被略過的檔案會列出來。
- 上限：200 個檔案、單檔 512 KB、總計 5 MB（沿用執行站）。超過時任務失敗並說明。
- 按「可以」時：
  1. 逐檔確認專案目前的內容仍和開始時相同；不同就回 409 並列出檔案，任務留在等待核准。
  2. 備份要動的檔案，記下「寫回中」。
  3. 逐檔寫到暫存檔再替換；任何一步失敗就全部還原。
  4. 後端在中途被關掉時，重啟後先還原到寫回前的狀態，任務回到等待核准。
- 復原：用備份還原，同樣先確認檔案沒有再被改過。備份保留最近 20 次。

### S10 關卡
- session 線的任務**一定**會停下來等核准，不受任務的核准設定影響。沿用 `awaiting_approval` 狀態與 `task:awaiting_approval` 事件，`approval` 值用現有的 `after_qa`（最後一次檢查通過之後）。
- 「重做」沿用 reject；新增「放棄」：不寫回，任務標為失敗，原因是「使用者放棄」。

### S11 重啟與中止
- 後端重啟：讀資料庫的 session 狀態。容器還在就從上次的位置繼續讀；容器不在但 `/state` 還在就用 `--resume` 接續；都不在就標為失敗。接續次數有上限，避免反覆重啟一直花錢。
- runner 重啟：現有的 `cleanup_stale` 會刪掉所有沙盒。session 容器改用不同的標籤，只刪除沒有登記的。
- 中止：先讓通行碼失效，再停止容器，確保不會再產生費用。已完成的修改保留供查看。
- 沒有主人的容器、網路與空間，由 runner 定期清除。

### S12 事件與畫面
- 新事件：`session:agent`（開始、目前動作、結束）、`session:usage`（花費與上限）。lead 沿用 `station:update` 與 `agent:phase`。
- 快照只有 session 線才多出 `mode` 與 `session`（目前的 subagent、花費、上限），`seats` 線的資料不變。
- subagent 的桌子由 `session:agent` 產生，沿用現有的入場與離場動畫，不寫進專案的 agent 名單。畫面最多顯示 lead＋7 張桌子，其餘收進「還有 N 人」。
- 「目前動作」只顯示工具與檔案或指令的摘要，長度有限，並遮蔽像金鑰的字串；更新頻率比照現有的 token 節流。
- 等待核准的桌子多一顆「看差異」，打開檔案清單、逐檔差異、測試結果與花費，並可核准、重做或放棄。
- 差異用純文字逐行上色，不執行也不渲染檔案內容，不新增前端套件。

### S13 Mock
- `FakeSession` 播放和真的 CLI 相同格式的事件，走同一套解析程式。情境由任務標題的標記指定：`[solo]`、`[team]`、`[fix]`、`[cap]`、`[error]`，沒有標記時用 `[team]`。
- `FORCE_MOCK=true` 時不需要 gateway、Docker 或網路。Mock 只會提出新增一個標明為示範的檔案，核准後才寫入。

### S14 專案筆記
- 存在新表 `project_notes`，每條有內容、狀態（`approved`／`proposed`）、來源任務與時間。上限：已核准 40 條、每條 300 字、總長 8 KB；待處理的提議最多 40 條，超過時不再收新的並在畫面提示。
- lead 的指示附上目前的筆記與編號，並要求結束前把提議寫到 `$HOME/notes.json`（新增、修改某編號、刪除某編號，每張任務最多 5 條）。只提議程式碼與 `CLAUDE.md` 看不出來的事。
- 後端讀取後驗證格式、長度與疑似金鑰的字串；格式不對就略過，不影響任務結果。每一輪都重讀，以最後一輪為準。
- 任務開始時把當時的筆記存進 `session_runs`，所以重做與接續都使用同一份，紀錄裡也查得到當時讀到什麼。
- `approve` 多一個選填的 `notes`（要存入的提議與修改後的文字）。先寫回程式，成功後才存筆記；衝突時兩者都不生效。沒帶 `notes` 時提議維持待處理。
- 修改或刪除的提議若對應的條目已被改過，標示「原條目已變更」，由使用者重新決定。
- 筆記會影響之後的所有任務，而內容可能受專案裡的惡意文字影響，所以一定要使用者核准，並以「參考資料」的形式附上，說明它不能改變固定指示與限制。
- 復原已寫回的程式時，不會自動移除筆記，但會提示有哪些筆記來自這張任務。

## Affected Files & Modules

**新增**
- `gateway/`：服務、測試、Dockerfile（`fastapi`、`uvicorn`、`httpx`，都是專案已使用的套件）
- `runner/sessions.py`、`runner/images/claude-cli/`（執行檔與 hook）
- `backend/core/session/`：`orchestrator.py`、`driver.py`（輪次與狀態）、`events.py`（解析 CLI 輸出）、`prompts.py`、`changes.py`（差異、寫回、復原）、`gateway_client.py`、`notes.py`、`fake.py`
- `backend/api/sessions.py`、`backend/api/notes.py`、`backend/db/migrations/versions/0006_session_lines.py`
- `frontend/src/components/panels/ChangesPanel.tsx`、`NotesPanel.tsx`、`frontend/src/state/sessionAgents.ts`

**修改**
- `backend/core/project_pipelines.py`、`runtime.py`、`usage_tracker.py`、`task_history.py`、`stores/*`、`db/models.py`、`models/lineup.py`、`api/agents.py`、`api/tasks.py`
- `runner/app.py`、`compose.runner.yml`、`.github/workflows/ci.yml`、`README.md`
- 前端：`LinesPanel`、`Floor`、`Desk`、`GateControls`、`TaskDetail`、`reducer.ts`、`selectors.ts`、`guards.ts`、`types/*`

**不改**：`pm_agent.py`、`swe_agent.py`、`qa_agent.py`、`devops_agent.py`、`ws_manager.py`、`api/websocket.py`、`pipeline_graph.py`，以及既有測試的預期值。

## Data Model / API Changes

**Migration 0006**（只新增）
- `pipelines.mode`（預設 `seats`）、`pipelines.session`（JSONB，可為空）
- `session_runs`：對應一筆 `task_runs`；session 編號、狀態、第幾輪、讀取位置、上限、花費、接續次數、測試結果、差異摘要、寫回狀態
- `session_agents`：每個 subagent 的編號、名稱、角色、模型、開始與結束時間、結果、摘要、用量與費用
- `project_notes`：專案筆記與待處理的提議（S14）

`session` 設定：`lead_name`、`model`、`delegation`、`instructions`、`max_concurrent`（1–8，預設 4）、`max_total`（0–30，預設 10）、`budget_usd`（0.1–20，預設 2）、`timeout_min`（5–120，預設 30）。

**REST**

| 路徑 | 用途 |
|---|---|
| `POST`／`PUT /pipelines…` | 多了選填的 `mode`、`session` |
| `GET /tasks/{id}/changes` | 檔案清單、差異、測試結果、花費；還原時放不回原位、另存在旁邊的舊檔（`beside`，重啟後仍在，使用者移走後就不再列出）；`agents[].commands`：每個人執行過的指令與輪次，每人留最後 200 個、每個 500 字、遮蔽疑似金鑰。存在 session 資料夾的 `commands.json`，不動資料表，差異清掉後仍保留 |
| `POST /tasks/{id}/approve` | session 線：寫回；衝突時 409；多了選填的 `notes` |
| `POST /tasks/{id}/reject` | 多了選填的 `budget_usd` |
| `POST /tasks/{id}/abandon` | 放棄 |
| `POST /tasks/{id}/stop` | 中止進行中的 session |
| `POST /tasks/{id}/changes/undo` | 復原已寫回的修改 |
| `GET`／`POST /projects/{id}/notes`，`PUT`／`DELETE …/notes/{note_id}` | 查看、新增、修改、核准與刪除筆記 |

`/api/health` 增加 gateway 狀態。既有欄位與事件的意義不變。

## Risks & Mitigations

| 風險 | 做法 |
|---|---|
| 費用比預期高 | gateway 強制上限、預設自己判斷、畫面即時顯示花費；真模型測試每次都要使用者同意 |
| 專案程式利用通行碼直接呼叫 Claude | 擋不住，但只能用掉這張任務的額度，拿不到金鑰，也不能用伺服器端工具連外 |
| 專案內容送到 Claude | 使用真模型本來就會發生；`.env*` 與排除項目不進副本 |
| CLI 改版後事件格式改變 | 固定版本；解析時略過不認識的事件；保存一份真實輸出當測試資料 |
| runner 權限變大（建立網路與空間） | 參數由 runner 固定，後端只能傳允許的欄位；加上隔離測試 |
| 不同平台的網路行為不同 | 隔離測試在 macOS 與 Linux CI 都跑；DNS 與連回主機都要測 |
| 磁碟用量 | 任務結束就刪除 `/work` 與 `/state`；差異與備份有數量上限 |
| 兩條線改到同一個檔案 | 寫回時檢查衝突，後核准的會被擋下並列出檔案，不自動合併 |
| 錯誤或惡意的筆記影響之後的任務 | 一律由使用者核准、可看到來源任務、隨時可刪；筆記不能放寬任何限制 |
| 需要外部套件的專案跑不了 | 已知限制，由 `sandbox-dependencies` 處理；畫面說明原因 |
| 範圍大 | 分六批，每批都能獨立驗收，舊模式全程可用 |

### 建議的分批

1. **確認剩下的未知**：後端中斷後繼續讀取、正常中止、用假的 Claude 伺服器測 gateway 的上限。不花錢。
2. **gateway 與 runner 的 session 容器**，含隔離測試。
3. **後端**：資料表、狀態流程、Mock session、系統測試、重啟與中止。
4. **差異、核准、寫回與復原**，以及專案筆記。
5. **畫面**：線的設定、動態桌子、花費、差異面板、專案筆記；截圖由另一個 agent 驗證。
6. **真模型驗收**（AC15），需要使用者同意與費用上限。

第 5 批完成就能用 Mock 完整示範；第 6 批通過後才建議在 8090 開啟真模型。

## Non-Goals Reaffirmed

- 不移除固定座位模式，也不改變它的行為。
- 不支援 Claude 訂閱帳號付費、其他廠商的 CLI。
- 不自動 commit、push 或開 PR，不自動合併衝突。
- 不處理外部套件安裝與瀏覽器截圖。
- 不共用對話、不做自動記憶（只有使用者核准的專案筆記），也不讓一個 lead 指揮多條線。
- 不支援檔案模式與 legacy 引擎。
