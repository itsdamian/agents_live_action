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

待使用者確認；合併到 `dev` 前請在畫面上實際看一次（http://localhost:8090）。

### AC13（選做、付費）

尚未執行。依使用者 2026-12-03 指示，要用 `/Users/damian/personal_workplace/` 底下**目前實際的專案**執行；開始前先與使用者確認專案、任務與預算（上限 2 美元）。

## 後續待辦（不在本規格範圍，2026-12-03 使用者同意列入）

- **自動偵測專案語言並預選範本**：目前執行站完全手動（選範本、開開關、新增「執行」座位），沒有任何程式會看專案內容。想法：專案根目錄有 `go.mod` → 預選 Go 範本，有 `pom.xml` → 預選 Java 範本，仍由使用者在「執行環境」面板確認。
  相關限制：沙盒沒有網路；Go 只能用標準函式庫；Java 只有 JDK 與 JUnit 5.10.2；沙盒內只有 SWE 這次輸出的檔案，不含專案原有程式碼。
- 「執行環境」面板的指令以空白切開、不支援引號；需要時改成每個參數一個欄位。
- 「執行環境」入口目前在操作列，原規格寫「Header 選單」。
