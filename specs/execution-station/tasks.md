# Tasks：執行站（在沙盒裡真的跑程式）

Status: CONFIRMED（2026-11-30 使用者確認；擬定於同日。付費項目 Task 29 留到最後驗證階段才做，之前一律 `FORCE_MOCK=true`）

> 依據：`spec.md`、`plan.md`（皆 CONFIRMED 2026-11-26）。括號內是對應的 AC、需求（R）或 plan 決策（E）。
> 標示：〔BE〕後端、〔RN〕runner、〔FE〕前端、〔Ops〕部署／CI、〔使用者〕需要使用者本人。
> 測試規則沿用 live-action-hud：驗收一律 `FORCE_MOCK=true`，不連網；需要 Docker 的整合測試與既有 Testcontainers 測試相同。
> 基底分支：從 `dev` 開 `feat/execution-station`。

## 範圍

| 里程碑 | 任務數 | 說明 |
| --- | --- | --- |
| M0 前置 | 1 | Docker 行為 spike（plan Risks 第一項） |
| M1 runner 服務 | 5 | 獨立服務、沙盒、隔離測試、compose |
| M2 後端核心 | 11 | 座位類型、DB、設定、解析、工作區、RunAgent、路由、事件 |
| M3 API 與整合 | 3 | REST、runtime、端對端整合測試 |
| M4 前端 | 4 | 型別、桌子、詳情、設定面板、e2e |
| M5 CI、文件、收尾 | 4 | CI、README、重啟測試、總驗收 |
| **合計** | **28**（另 1 個選做） | |

建議順序：M0 → M1（可與 M2 前半平行）→ M2 → M3 → M4 → M5。M4 的前端工作只依賴 Task 14（事件型別）與假 runner，可在 M3 進行時平行開始。

## M0 前置

- [x] 1. 〔RN〕**Docker 行為 spike**（macOS 已完成 21/21，2026-11-30；Linux 待 Task 25 的 CI 補驗）：寫一支一次性腳本（放 `runner/spike/`，不進正式程式），在 macOS Docker Desktop 與 Linux 各驗證：匿名 volume 掛 `/workspace`＋啟動前 `put_archive` 放檔 → `exec_run` 執行 → 逾時 kill → `auto_remove` 後容器與 volume 都消失；非 root（65534）能讀寫 `/workspace`；`tmpfs /tmp` 可寫。 — done when: 結果寫進 `plan.md` Risks 該列（成功或改用 `exec tar -x` 的決定）；兩個平台的結論都有記錄。

## M1 runner 服務

- [x] 2. 〔RN〕**runner 骨架與驗證**：`runner/app.py`（FastAPI）、`auth.py`；首次啟動產生隨機 token 寫入 `runner-secret` volume 的檔案；`GET /health` 回 `status`／`docker`／`images`；所有 `/v1/*` 需要 `Authorization: Bearer`（E7、R7）。 — done when: 單元測試：無 token／錯 token 回 401（AC9 後半），正確 token 的 `/health` 回 200；token 檔在第二次啟動時沿用不重產。
- [x] 3. 〔RN〕**沙盒工作區（建立／刪除）**：`runner/sandbox.py`、`POST /v1/workspaces`（multipart：`spec`＋`files` tar）、`DELETE /v1/workspaces/{id}`；容器參數照 E7 寫死（`network_mode=none`、`user 65534`、唯讀根、`cap_drop ALL`、`no-new-privileges`、1 GB、1 CPU、256 pids、`sleep ttl`、`auto_remove`、`ala.runner` 標籤）；映像檔允許清單在 runner 端檢查（`RUNNER_IMAGE_ALLOWLIST`）；啟動時清除帶標籤的殘留容器；映像檔不在本機時拉取。 — done when: 整合測試（需 Docker）：建立後容器參數與 E7 一致（`docker inspect`）；允許清單外的映像檔回 4xx；刪除後 `docker ps -a` 找不到、殘留容器在 runner 重啟時被清掉；TTL 到期後容器自行消失。
- [x] 4. 〔RN〕**執行指令（NDJSON 串流）**：`POST /v1/workspaces/{id}/exec`，argv 不經 shell；逾時 kill 整個容器並標 `timed_out`、後續指令標「因逾時未執行」；每指令輸出保留開頭 64 KB＋結尾、總計 ≤ 1 MB 並標 `truncated`；`RUNNER_MAX_WORKSPACES`（預設 2）以 Semaphore 排隊。 — done when: 整合測試：回傳 `started`→`exited`（含 `exit_code`、`duration_ms`）；逾時指令在上限內被停止；超大輸出被截斷且標記；第 3 個並發工作區排隊而非失敗。
- [x] 5. 〔RN〕**隔離測試（AC6）**（macOS 通過；Linux 待 Task 25 的 CI 補驗）：在 `runner/tests/` 以真實容器逐項驗證：連網失敗、寫入工作區以外路徑失敗、`id -u` 非 0、超過記憶體上限被停止、fork bomb 受 pids 上限限制、逾時被強制停止並記為失敗、結束後 `docker ps -a` 與工作區都沒有殘留、沙盒環境變數中沒有任何金鑰（runner 帶 `FAKE_SECRET_KEY` 啟動時也看不到）。 — done when: 上述每項各有一個測試且在 Linux 與 macOS 皆通過。
- [x] 6. 〔Ops〕**runner 映像檔與 compose**：`runner/Dockerfile`、`requirements.txt`、`compose.runner.yml`（runner 服務掛 Docker socket、內部網路、不對主機開 port、`runner-secret` volume；backend 唯讀掛該 volume 並設 `RUNNER_MODE=remote`）、`docker-compose.yml` 的 backend 預設 `RUNNER_MODE=${RUNNER_MODE:-off}`。 — done when: compose 設定測試（AC9）：backend 服務沒有 docker.sock 掛載、沒有 privileged、沒有 Docker 相關權限；`docker compose config`（不含 runner 檔）與現在一致（AC10 前半）；`docker compose -f docker-compose.yml -f compose.runner.yml up` 後 runner 健康檢查通過（AC10 後半）。

## M2 後端核心

- [x] 7. 〔BE〕**`run` 座位類型與驗證**：`models/lineup.py`（`KINDS` 加 `run`、`LOOKS` 加 `visor`、`run` 前方至少一個 `make`、`run` 的 `llm` 必須為 null 且無 prompt）、`db/models.py` 的 `AGENT_KINDS`；`AgentView.effective_llm` 為 `sandbox`（E1）；忙碌時改 `kind` 的 409 規則照樣適用。 — done when: 單元測試：合法／非法編制（run 在最前、無 make、帶 llm）各有對應的繁中錯誤；既有 lineup 測試全綠。
- [x] 8. 〔BE〕**migration 0002 與資料表**：`0002_execution.py`：`agents.kind` CHECK 加 `run`；新表 `task_run_executions`（`run_id` FK CASCADE、`seq`、`station`、`passed`、`commands` JSONB、`report_path`、`at`；UNIQUE(`run_id`,`station`,`seq`)）；`tests/test_migrations` head 改 `0002`。 — done when: 升級與降級測試通過；新表約束（重複 `seq`、FK 連動刪除）有測試。
- [x] 9. 〔BE〕**專案執行設定與 Go 範本**：`core/execution/settings.py`、`templates.py`（Go 範本，映像檔釘 digest）；驗證規則（argv 1–32 個非空字串、指令 ≤ 10、`timeout_s` ≤ 600、`total_timeout_s` ≤ 1200、`env` key 不得為 `*_KEY`／`*_TOKEN`／`*_SECRET`）；後端映像檔允許清單檢查；`backend/config.py` 新增 `RUNNER_MODE`、`RUNNER_URL`、`RUNNER_TOKEN_FILE`、`FAKE_RUNNER_FAIL_FIRST`、`MOCK_RUN_FAIL_FIRST`。 — done when: 單元測試涵蓋每條驗證規則的合法與非法輸入；Go 範本通過自己的驗證；`RUNNER_MODE` 預設為 `off`。
- [x] 10. 〔BE〕**檔案清單解析**：`core/execution/manifest.py`：解析 ```` ```<lang> path=... ```` 區塊與 ```` ```run-commands ```` JSON；路徑規則（拒絕絕對路徑、`..`、反斜線開頭、`.git/`、`.env*`、`agents/`、`deliverables/`、`logs/`；單檔 ≤ 512 KB、總量 ≤ 5 MB、≤ 200 檔）；被拒項目收集成清單；沒有 `path=` 的區塊不進工作區；建議指令只收允許清單內的執行檔、≤ `max_suggested` 個，其餘標「未執行：不在允許清單」（R2、R5、E3）。 — done when: 單元測試涵蓋 AC7 的 `../x`、絕對路徑、`.env` 被拒；解析不到檔案時回「空」讓上層判 `failed`；多個 make 依座位順序疊加、後者覆蓋。
- [x] 11. 〔BE〕**工作區建構**：`core/execution/workspace.py`：走訪 `projects/<p>/`，排除 `.git/`、`.env*`、`deliverables/`、`logs/`、`agents/`、`node_modules/`、`__pycache__/` 與設定的 `exclude`；略過 symlink；副本上限 20 MB（超過 → `error`）；疊上檔案清單；記憶體內打 tar（owner 65534、0644／0755）。 — done when: 單元測試：排除項目都不在 tar 內；同路徑覆蓋；symlink 被略過；執行前後 `projects/<p>/` 的雜湊相同（AC7 後半）。
- [x] 12. 〔BE〕**runner client**：`core/execution/runner_client.py`：`Runner` protocol（`create`／`exec`／`delete`）、`RemoteRunner`（httpx 同步，讀 token 檔；連線失敗、401、映像檔不允許、建立失敗 → `RunnerUnavailable`／`RunnerRejected`）、`FakeRunner`（預設全過；`FAKE_RUNNER_FAIL_FIRST` 讓每個任務第一次第一個必要指令失敗；尊重 `MOCK_STEP_DELAY_MS`，真實 runner 不套用）。 — done when: 對真的 runner（Task 3–4）的整合測試通過；對無 runner／錯 token 的測試得到可讀的錯誤型別；`FakeRunner` 兩種模式各有測試。
- [x] 13. 〔BE〕**報告與 `RunAgent`**：`core/execution/report.py`（完整報告 markdown、交給 QA 的 16 KB 截斷版、退件意見摘要）；`agents/run_agent.py`（建立 → 依序執行設定指令 → 執行通過檢查的建議指令 → `finally` 一定刪除 → 組報告；`fail_on_output`；整體逾時；`passed` 只看必要指令）；`AgentResult.meta`；logs 不含工作區檔案內容（E9）。 — done when: 用 `FakeRunner` 的單元測試：全過 → `passed`；必要指令失敗 → `failed` 且摘要含指令與輸出；建議指令失敗不影響 `passed`（AC8 後半）；runner 例外 → `success=False`（`error`）且仍呼叫 `delete`；`provider="sandbox"`、token 為 0，不產生花費紀錄。
- [x] 14. 〔BE〕**路由、節點與事件**：`core/pipeline_graph.py`：`make_seat_router`／`seat_paths`／`_rework_targets` 讓 `run` 視同可退件座位、state 新增 `run_passed`、`make_run_seat`（`failed` → 退回最近前方 make 並計 `rework_count`，上限訊息 `f"{ID.upper()} still failing after {n} reworks"`；`error` → `fail` 不重做）、`gate_seat_index` 不把 `run` 算成 check、`with_phases` 的 `intake`／`exec`／`verdict`（exec 進度由 thread-safe queue 交回 event loop）；`core/pipeline.py` 的 `_run_station` 支援 progress 回呼；新事件 `run:executed` 與 `agent:phase` 的 `exec` 值。 — done when: 以 `FakeRunner` 的圖測試：AC3（第一次失敗、第二次通過、`rework_count == 1`）、AC4（每次失敗 → 任務失敗，原因字串正確）、AC5 的 `error` 路徑（不重做、原因可讀）；`after_qa` 閘門語意測試；事件序列符合 E10。
- [x] 15. 〔BE〕**prompt 與 Mock 的檔案清單**：`agents/base_agent.py` 新增 `FILE_MANIFEST_NOTE`、`EXECUTION_REPORT_NOTE`（與 `NO_EXECUTION_NOTE` 放一起）；SWE／自訂 make／QA／check 依編制選 note（run 前方 make 用 manifest note、run 後方審查者用 report note、無 run 時維持 `NO_EXECUTION_NOTE`）；`core/llm_client.py` 的 Mock SWE 只在 prompt 含 manifest 標記時輸出該範本最小可通過的檔案清單，`MOCK_RUN_FAIL_FIRST` 時第一次輸出編譯不過的版本。 — done when: **AC1 測試**：預設三站編制的 SWE prompt、Mock 輸出、事件序列與既有 golden 逐筆相同、既有後端測試全綠；含 run 的編制才出現新 note；QA 的 prompt 含執行報告（AC2 前半）。
- [x] 16. 〔BE〕**執行紀錄持久化**：`core/task_history.py` 的 `HistoryRecorder` 收 `run:executed` → 寫 `task_run_executions`（`core/stores/{memory,pg}.py` 兩邊）；`GET /tasks/{id}` 新增 `executions`（依 run 分組，含報告交付檔路徑）；完整輸出寫成交付檔 `NN_<seat>_report.md`；`GET /history` 的便條卡片多 `run_passed`。 — done when: memory 與 pg store 的契約測試皆通過；任務結束後 `executions` 與交付檔內容一致；後端重啟（重建 store）後仍讀得到（AC12 前半）。
- [x] 17. 〔BE〕**Java 範本與映像檔**：`runner/images/java/Dockerfile`（Temurin JDK 21＋Maven，建置時預熱標準 plugin 與 JUnit 5 到本機 repository）、`templates.py` 的 Java 範本（`mvn -o -q -B compile`／`test`）、Mock 的 Java 最小檔案清單。 — done when: 映像檔在無網路下建出可用的 Maven 環境；以 Java 範本的 Mock 檔案清單在真實 runner 跑 `compile` 與 `test` 通過（需 Docker 的整合測試）；超出預熱清單的相依以可讀的離線錯誤失敗。

## M3 API 與整合

- [x] 18. 〔BE〕**REST 與 runtime**：`api/execution.py`（`GET`／`PUT /api/projects/{p}/execution`、`GET /api/execution/templates`；閒置 200、忙碌 202、驗證 422、legacy／檔案模式或 `RUNNER_MODE=off` 啟用時 409）；`api/agents.py` 的 `kind: "run"` 驗證（專案未啟用執行時 422）；`core/runtime.py`：建 `RunAgent`、依編制選 prompt note、設定變更 → 重建 agent＋`request_lineup`；`/api/health` 與 snapshot 新增 `runner: {mode, ok}`；`core/project_scanner.py` 首次掃描匯入 `execution.yaml`。 — done when: API 測試涵蓋各狀態碼與生效時機（比照 25b）；`runner` 欄位在 off／fake／remote 三種模式下正確；`execution.yaml` 只在首次掃描匯入、之後以 DB 為準。
- [x] 19. 〔BE〕**端對端整合測試（真的 runner＋Go 映像檔）**：以假 SDK 物件驅動 PM → SWE → 執行站 → QA：AC2（通過、QA prompt 含報告、任務完成）、AC3、AC4、AC5（runner 未啟動／映像檔不在允許清單／映像檔不存在）、AC7（`.env`、`.git/` 不進沙盒；惡意路徑被拒並寫入報告；原專案雜湊不變）、AC8（允許清單內的建議指令被執行、清單外標「未執行：不在允許清單」、建議指令失敗不單獨觸發退件）。 — done when: 上述每個 AC 至少一個測試，在需要 Docker 的 CI job 與本機皆通過。
- [x] 20. 〔BE〕**假 runner 模式的完整跑通**：`RUNNER_MODE=fake` 下用 Mock 跑完整流程（含 `FAKE_RUNNER_FAIL_FIRST` 的退件）、`MOCK_STEP_DELAY_MS` 只套用在假 runner；沒有 Docker 的環境可執行。 — done when: 不需要 Docker 的測試涵蓋通過與先失敗後通過兩種流程，事件序列固定，可作為前端 replay 的錄製來源。

## M4 前端

- [x] 21. 〔FE〕**型別、新增 agent 表單、桌子**：`types/{events,api}.ts`（`AgentKind` 加 `run`、`run:executed`、`exec` phase、`sandbox` provider、`runner` health）；`AddAgentForm` 可選「執行」（專案未啟用或 runner `off` 時停用並說明原因，不顯示 prompt 與模型欄位）；`Desk` 的 `visor` 造型、「沙盒」徽章、`exec` 逐指令進度顯示、verdict 與 check 相同。 — done when: 元件測試涵蓋停用狀態與說明文字、徽章、逐指令進度、通過／退件兩種 verdict；既有前端測試全綠。
- [x] 22. 〔FE〕**任務詳情「執行報告」分頁與便條牆標示**：`TaskDetail` 新分頁列出每次執行的指令、結束碼、耗時、截斷標示、建議／略過標示，並連到完整報告交付檔；便條卡片的「執行 ✓／✗」小標示。 — done when: 元件測試以 `executions` 固定資料驗證各欄位與連結；重啟後端後重新載入仍顯示（AC12 前端部分）。
- [x] 23. 〔FE〕**「執行環境」設定面板**：`ExecutionPanel`（Header 選單）：啟用開關、範本（Go／Java）、映像檔下拉（只列允許清單）、指令清單編輯（argv、必要、逾時）、上限唯讀顯示、runner 狀態；儲存時處理 200／202／422／409 的訊息。 — done when: 元件測試涵蓋範本帶入、驗證錯誤顯示、202「任務結束後生效」提示、runner `off` 時的說明。
- [ ] 24. 〔FE〕**replay 錄製與 e2e**：用 Task 20 的假 runner 錄 `recorded-exec.jsonl`；`fakeServer` 支援 run 座位；Playwright e2e（AC11）：新增 `run` 座位、派任務、看到逐指令進度與結果、開啟任務詳情的執行報告、失敗退件的流程。 — done when: e2e 在 CI 的假 runner 設定下通過，且不需要 Docker 或金鑰。

## M5 CI、文件、收尾

- [ ] 25. 〔Ops〕**CI**：`.github/workflows/ci.yml` 新增 `runner` job（runner 單元測試＋需 Docker 的沙盒整合測試，含拉 `golang` 映像檔）；changes 分流加 `runner/`、`backend/core/execution/`；images job 加 runner 與 `ala-sandbox-java` 建置；映像檔釘 digest。 — done when: PR 上新 job 綠燈；只改前端的 PR 不觸發 runner job；gitleaks 仍通過。
- [ ] 26. 〔BE〕**README 與設定範例**：`README.md` 新增「執行站」一節（啟用方式 `compose.runner.yml`、runner 掛 Docker socket 的風險說明、無網路限制與相依套件作法、Go／Java 範本與 Java 的支援範圍、假 runner 模式）；`.env.example` 新增相關變數；live-action-hud spec 非目標「匯入的程式碼不會被執行」的例外在文件中註明。 — done when: 照 README 從零啟用 runner 並跑通 Go 範本任務（Mock）；未啟用時 quickstart 步驟與現在相同。
- [ ] 27. 〔BE〕**重啟與孤兒清除驗證（AC12 後半、R10）**：整合測試：執行站執行中重啟後端 → 該任務依現行規則標 failed，runner 端工作區在 TTL 內被清除；runner 執行中重啟 → 執行站結果 `error`。 — done when: 兩個情境各有測試，且測試結束後 `docker ps -a --filter label=ala.runner=1` 為空。
- [ ] 28. 〔使用者〕**總驗收（AC1–AC12）**：逐項對照 `spec.md` 的 AC 勾稽表（寫進 `progress.md`），在乾淨的 `docker compose -f docker-compose.yml -f compose.runner.yml up --build` 下手動跑一次通過與一次失敗退件的流程；使用者確認後合併到 `dev`。 — done when: 每個 AC 有對應測試或手動紀錄；使用者簽收。

## 選做（需要使用者同意，會產生費用）

- [ ] 29. 〔使用者〕**AC13 真實驗證**：重跑 `payment-guardian` tasks.md 第 3 項（Sonnet 5.5，預算上限 2 美元），編制含執行站。 — done when: 執行站跑出真實的 `go build`／`go test` 結果、QA 依此判斷、不再因缺執行證據退件；實際花費記錄在 `progress.md`。
