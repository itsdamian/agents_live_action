# Progress: Execution Station

## Task 28 驗收（2026-12-03）

分支 `feat/execution-station`。AC13（付費、選做）見最後。

### AC 勾稽表

| AC | 內容 | 證據 |
| --- | --- | --- |
| AC1 預設零差異 | 沒有 `run` 站時事件與 SWE prompt 逐筆相同 | `backend/tests/test_execution_prompts.py`（AC1 區）、既有特徵化與 golden 測試全綠（後端單元 1825 通過） |
| AC2 通過流程 | 真 runner＋真 `golang` 映像檔，QA prompt 含執行報告 | `tests/integration/test_execution_e2e_real.py::test_ac2_*`；手動：任務 C 一次通過，4 個指令結束碼 0 |
| AC3 失敗退件 | 第一次編譯失敗、退件意見含失敗指令與輸出、第二次通過、`rework_count == 1` | `test_ac3_*`；手動：任務 A 第一次 `go build` 結束碼 1，退回後第二次通過，`rework_count 1` |
| AC4 重做上限 | 每次失敗 → 任務失敗 `RUNNER still failing after 3 reworks` | `test_ac4_*` |
| AC5 基礎設施錯誤 | runner 未啟動／映像檔不在允許清單／映像檔不存在 → 失敗、不重做 | `test_ac5_*`（三個） |
| AC6 隔離 | 無網路、不可寫工作區外、非 root、無 capabilities、記憶體與程序數上限、逾時強制停止、結束後無殘留、環境變數無金鑰 | `runner/tests/test_isolation.py`（17 個，真 Docker）；CI `runner` job 在 Linux 重跑 |
| AC7 機密檔排除 | `.env`、`.git/` 不進沙盒；`../x`、絕對路徑、`.env` 被拒並寫入報告；專案雜湊前後相同 | `test_ac7_*` |
| AC8 SWE 建議指令 | 清單內執行並列出；清單外「未執行」；失敗不單獨觸發退件 | `test_ac8_*` |
| AC9 後端無 Docker 權限 | 後端容器沒有 socket；runner 無密鑰回 401 | `runner/tests/test_compose.py`、`test_auth_health.py`；手動：backend 容器內 `/var/run/docker.sock` 不存在、`runner without token -> 401` |
| AC10 quickstart 不變 | 不加 runner 時行為同現在；加了多一個 runner 且健康 | `test_compose.py`；手動：`docker compose config --services` 只有 postgres／backend／frontend；加 `compose.runner.yml` 後 4 個服務健康，`/api/health` 回 `runner: remote, ok` |
| AC11 畫面 | 逐指令進度與結果、任務詳情執行報告、可新增 `run` 座位（假 runner） | 前端 Vitest 547；`npm run e2e:exec`（7 個，真後端＋假 runner）；`npm run e2e` 含 `recorded-exec`（51 個） |
| AC12 歷史與重啟 | 重啟後仍可看到執行紀錄；執行中重啟 backend 任務標 failed、沙盒在存活時間內清除；runner 重啟 → `error` | `tests/integration/test_execution_restart_real.py`（2 個，真 SIGKILL）；手動：重建 backend 容器後 task-004 的 2 次執行與報告連結、便條牆 `run_passed` 仍在 |

### 手動驗收記錄（乾淨環境）

`FORCE_MOCK=true MOCK_RUN_FAIL_FIRST=true docker compose -p ala-accept -f docker-compose.yml -f compose.runner.yml up --build -d`（新 volume，結束後 `down -v`）。範本 Go，編制 PM → SWE → 執行 → QA：

- 任務 A（失敗退件）：第 1 次 `gofmt` 0、`go build` 1、`go vet` 1、`go test` 1 → 退回 SWE → 第 2 次全 0 → 完成，`rework_count 1`。
- 任務 B：同 A（Mock 的壞檔案清單每張任務各一次）。
- 重建 backend（`MOCK_RUN_FAIL_FIRST=false`）後任務 C：一次通過，`rework_count 0`。
- 每個階段結束 `docker ps -a --filter label=ala.runner=1` 皆為空。

### 驗收時順手修的

- `compose.runner.yml` 的 backend 多傳 `MOCK_RUN_FAIL_FIRST`（預設 false），否則 Docker 下看不到示範用的退件。

### 簽收

**使用者簽收（2026-12-03）**，合併到 `dev`。

### AC13 真實驗證（2026-12-03，使用者同意；專案為 `/Users/damian/personal_workplace/payment-guardian`）

**通過。** 實際花費 **0.055 美元**（6 次呼叫、輸入 10,032／輸出 6,328 tokens，預算上限 2 美元）。

- 環境：獨立 compose 專案 `ala-real`（`compose.runner.yml`、真 runner、真 Docker 沙盒），`FORCE_MOCK=false`，專案模型 `claude-sonnet-5-5`，`DAILY_BUDGET_USD`／`PROJECT_BUDGET_USD` 以暫時的 override 檔鎖在 2（`.env` 裡是 5／20，不會自動套用）。
- 專案：把 payment-guardian **複製**到 `projects/payment-guardian/`（原專案未動；副本列在本機 `.git/info/exclude`）。任務為 `specs/payment-notification-tracker/tasks.md` 第 3 項（domain 資料模型），在描述補上欄位與檔案位置（`core/go.mod`、`core/domain/record.go`、測試）。
- 編制：PM → SWE → 執行 → QA（皆 Sonnet 5.5）；執行站用 Go 範本，指令改為 `gofmt -l core`、`go -C core build／vet／test ./...`（專案的 Go 模組在 `core/`）。
- 結果：SWE 第一次輸出就在沙盒通過 4 個指令（`go test`：`ok paymentguardian/core/domain 0.001s`，總耗時 9.6 秒）；QA 在報告的「Toolchain verification」逐項引用執行報告，判定 **PASS**，沒有重做、沒有因缺執行證據退件。與 11-24 的試跑（QA 因缺執行證據退件 3 次後任務失敗、9 次呼叫 0.30 美元）對照，原問題已消失。
- 這次真實執行沒有走到「失敗退件」；該路徑由 AC3／AC4 的整合測試與 Task 28 的手動驗收涵蓋。
- 踩到的設定細節（已寫進 README 的方向，不需改程式）：新專案放進專案區後，預設編制與 Mock 模型會**立刻自己跑一次任務**（0 美元）；要用真實模型，須先設好模型、啟用執行站並加入執行座位，再用 rerun 重跑。

## 後續待辦（不在本規格範圍，2026-12-03 使用者同意列入）

- 「執行環境」入口目前在操作列，原規格寫「Header 選單」。
- `backend/Dockerfile` 的 `python:3.11-slim` 尚未釘 digest（runner 的已釘）。
- 多條 pipeline：見 `specs/live-action-hud`（階段 4、5，Tasks 41–47、F16、F17），尚未開始，需先重新確認規格。

### 已處理（2026-12-03）

- **「執行環境」的指令不支援引號**：指令那一行現在支援引號（`"…"`、`'…'`、反斜線跳脫，邏輯在 `frontend/src/lib/argv.ts`），參數裡有空白也能輸入，例如 `go test -run "Test One|Test Two" ./...`。仍然不經過 shell，`$VAR`、萬用字元、管線都不會展開。範本的指令顯示得和以前一樣（沒有多餘引號）；引號沒結束、結尾的反斜線、空字串參數會在那一列旁邊說明，並擋下儲存。往返測試：`argvText` 寫出的字串，`tokenize` 一定讀回同樣的參數。

- **預算上限不吃命令列設定**（AC13 時踩到：容器只讀 `.env` 的 5／20，shell 設的 2 沒生效，是檢查才發現）：`docker-compose.yml` 的 backend 明確傳 `DAILY_BUDGET_USD`／`PROJECT_BUDGET_USD`（`${VAR:-}`），優先順序 shell → `.env` → 空（無上限）；用 `docker compose config` 驗證四種情況（只有 `.env`、指令列覆蓋、完全沒設、疊加 `compose.runner.yml`），並在真容器內確認。另外：填了但讀不懂的上限（如 `2usd`）現在會在日誌警告「沒有套用上限」（以前靜默當成沒設）；後端啟動時印出生效的上限。

- **自動偵測專案語言並預選範本：決定不做**（使用者同意，2026-12-03）。理由：範本是專案一次性設定、只省一次點擊；範本還決定 SWE 的提示（要在 SWE 動手前就選好），QA 讀程式碼取代不了真實執行；混合語言專案（例如 payment-guardian：Go core＋Android＋iOS）與全新專案偵測不到或會猜錯。頂多之後在「執行環境」面板加一行不自動套用的提示。

- **新專案放進專案區會立刻在 Mock 下自己跑一次任務**（AC13 時踩到）：新增 `AUTO_START_TASKS`（預設 true，行為與 Quickstart 不變）。設成 false 時，從 `tasks.yaml` 找到的待辦任務（啟動時、重啟後、之後新增的）留在待辦匣，任務詳情顯示「開始這張任務」，對應 `POST /api/projects/{p}/tasks/{id}/start`（202；已排入佇列／執行中／已結束回 409；未知任務 404）。只適用 `TASK_STORE=db`；畫面上新增的任務一律立刻開始。使用者選定此方案（2026-12-03）。

- UI 美化後的四個小問題：手機寬度下托盤獨佔上排、桌子兩張一排（桌寬 150→146，並修正舞台 padding 的計算）；回放模式的任務詳情與便條牆改用回放自己的事件（含執行報告）；指令編輯器的欄位名稱不再折行；「執行環境」編輯後顯示「有尚未儲存的變更」。
- `test_gate_restart.py` 在 CI 失敗 2／5 次：一般事件與 `agent:phase` 兩個頻道的先後混在一起比，本來就沒有保證。改成分頻道比較（`tests/pipeline_harness.py` 的 `signatures_by_channel`／`assert_same_channels`），單元與整合版都改了。
- Java 沙盒映像檔的 Maven 暖機在被 Maven Central 限流（429）時重試最多 5 次。
