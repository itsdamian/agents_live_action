# Tasks：Agent 工廠現場（Live-action HUD）＋動態編制＋資料地基

Status: CONFIRMED（2026-11-17 使用者確認；第 3 版，2026-11-17）

> 依據：`spec.md`、`plan.md`（皆 DRAFT 第 3 版，使用者確認後才可開始）。括號內是對應的 AC 或 plan 決策。plan 與 spec 中的「Task N／F N」引用都以本檔為準。
> 標示：〔BE〕後端 Developer、〔FE〕前端 Developer、〔QA〕QA、〔Lead〕team lead、〔使用者〕需要使用者本人。

## 範圍與工作量（誠實估計）

| 里程碑 | 任務數 | 相對工作量 | MVP |
| --- | --- | --- | --- |
| M0 前置與凍結 | 7（2 已完成） | 3% | ✔ |
| M1 鎖行為 | 2 | 3% | ✔ |
| M2 地基（DB、checkpointer、歷史） | 17 | 22% | ✔ |
| M3 React 舞台（與 M1–M2 平行） | 13 | 20% | ✔ |
| M4 動態編制 | 7 | 11% | ✔ |
| M5 API、LLM 選擇、整合、切換前端 | 6 | 8% | ✔ |
| M6 token 串流 | 5 | 5% | |
| M6b 中斷的站接著跑（階段 2b） | 2 | 3% | |
| M7 匯入＋編制規劃 | 11 | 12% | |
| M8 多條 pipeline 序列 | 4 | 5% | |
| M9 平行 | 5 | 4% | |
| M10 拆程序＋Redis（保留，排最後） | 4 | 4% | |
| **合計** | **83** | 100% | **MVP 52 個（含 2 個已完成），約 2/3 工作量** |

**可以砍或延後的**（依建議順序；使用者 2026-11-17 定案：**M10／Redis 與 Playwright 都保留，不在可砍清單內**）：`agents/import` 端點（保留 export）；`tasks/{id}/rerun` 與 `tasks/export`；選配 O1（唯讀狀態檔）、O2（取消待辦）、O4（清孤兒資料）本來就不在 MVP；編制規劃的 `Send` 平行摘要（改單次呼叫）；多條 pipeline 的 `route` 規則（只留明確指定）；點桌子的「最近 5 筆」小卡；檔案模式的 `/history`。

## 給執行者的須知

**分工與分支（三個工作階段＋Lead）**

| 角色 | 工作階段 | 分支／worktree | 可改的範圍 |
| --- | --- | --- | --- |
| 後端 Developer（〔BE〕） | 第一個 | `feat/hud-backend` | `backend/`、`docker-compose.yml`、`compose.expose-backend.yml`、`.gitignore`、`.env.example`、README 的後端段落 |
| 前端 Developer（〔FE〕） | 第二個（新增） | `feat/hud-frontend` | `web/`（F12 起為 `frontend/`）、README 的前端段落；F12 經 Lead 授權改 `docker-compose.yml` 的 frontend 服務 |
| QA（〔QA〕） | 第三個 | 各自的唯讀 worktree | 不改程式；只寫覆核報告（可新增攻擊用的暫時測試，但不 commit） |
| Lead | team lead | — | `specs/`、派工、整合分支 `feat/live-action-hud` |

- 兩個 Developer 平行工作，介面是 plan §4.1、§6（事件）、§7（REST），在 **Task 2 凍結**。凍結前：BE 只做 Task 1、3、3b、4、5；FE 只做 F1。
- Lead 在 `feat/anthropic-provider` 合併回 `dev`（`feat/default-engine-langgraph` 已於 1478392 合併）後，從 `dev` 開兩個 Developer 的 worktree。整合由 Lead 在 QA 關卡通過後處理。

**專案慣例**

- **不要 `git push`、不要 merge。** 每完成一個 task commit 一次：`Task <N>: <摘要>`（前端 `Task F<N>: ...`），**不要**加 `Co-Authored-By`、`Generated with` 之類的行；不要改 git config。不要 `git add -A`／`git add .`。`specs/` 由 Lead 維護，不要 commit。
- 不要碰 `.claude/worktrees/` 底下不屬於你的 worktree。
- 不要還原、修改、刪除使用者未 commit 的檔案（`projects/example-project/**`、`projects/logs/`）。
- **禁改清單**（每個 task 完成時 `git diff --stat <基底> -- <路徑>` 無輸出；例外寫在該 task）：
  - 既有測試檔：`backend/tests/test_*.py`、`backend/tests/pipeline_harness.py`。新測試放新檔；共用工具放新的 `backend/tests/hud_harness.py`（可 import `pipeline_harness`，不得修改它）。
  - `backend/agents/pm_agent.py`、`swe_agent.py`、`qa_agent.py`、`devops_agent.py`；`backend/api/websocket.py`；`backend/core/ws_manager.py`（Task 41 例外）；`backend/core/deliverables.py`（只可新增函式；Task 52 例外）。
  - 舊前端 `frontend/`：F1 起**凍結**，直到 F12 一次刪除（D14）。
  - `.env`、`projects/example-project/**`。
- `backend/core/llm_client.py`、`backend/agents/base_agent.py` 可改，但必須先有 Task 4 與 `feat/anthropic-provider` 的特徵化測試，改完那些測試一字不改仍全綠。
- 文件與學習註記用繁體中文；程式碼註解英文；LangGraph 學習註記 `# LangGraph 學習: ...`。
- 回報中列「結果：」；**不要自己勾選 `[x]`**。

**真實 LLM 與費用**

- 使用者的 `.env` 有真的 `ANTHROPIC_API_KEY` 與預算上限。**所有 Docker 實跑、驗收、錄製一律 `FORCE_MOCK=true`**（plan D22，Task 3b 實作），開始前先 `curl -s http://localhost:${FRONTEND_HOST_PORT:-8080}/api/health` 確認 `"force_mock": true`，否則立刻停止。
- 不得讀取、印出、要求金鑰。會產生費用的真實呼叫只出現在標「〔使用者〕同意、會產生費用」的步驟，且由使用者本人執行。

**如何跑測試**

- 後端（worktree 的 `backend/`，venv 為 `backend/.venv`，Python 3.11；**不要**用主目錄或系統 `python3`）：
  ```bash
  .venv/bin/python -m pytest -q                                  # 單元測試：不需要任何服務
  PIPELINE_ENGINE=legacy .venv/bin/python -m pytest -q
  .venv/bin/python -m pytest -q -m integration tests/integration  # 需要 Docker（Testcontainers）；沒有 Docker 會 skip 並印原因
  ```
  基準：`dev` 1478392 為 **419 passed**（QA 記錄）。anthropic 分支合併後由 Task 1 實測，之後以它為準。
- 前端（`web/`）：`npm ci`、`npm run typecheck`、`npm run test`（Vitest）、`npm run e2e`（Playwright）、`npm run dev`（Vite；`?replay=default-run` 不需後端；接後端見 plan §11.3，預設 proxy 到 `localhost:8001`）。Node ≥24（本機 v26.4.0）。
- 測試不得連網、不得呼叫真實 LLM、不得寫入 repo 的 `projects/`。

**必須停下來問**

1. 必須修改既有事件的名稱、data 的 key／值／順序、snapshot 既有 key，或任何既有測試的期望值。
2. 需要修改禁改清單中的檔案（任務內明列的例外除外）。
3. 需要新增 plan §13 以外的依賴，或安裝會升降 fastapi／starlette／pydantic／httpx／websockets 的主版本。
4. plan §15 的 API 實測與文件不符（含 anthropic SDK 的串流細節）。
5. 特徵化（檔案模式或 DB 模式）或 golden mermaid 失敗且找不到不改契約的修法。
6. 凍結後的事件／REST／資料表需要改動。
7. Docker 任務中 `/api/health` 不是 `force_mock: true`；環境有 `LANGSMITH_*`／`LANGCHAIN_*`；任何會發出真實 LLM 請求的動作。
8. 需要連網（Task 33 的手動 `curl -sI` 例外）。
9. 單一任務超過 2 小時未達 done when。
10. 需要 push 或 merge。

**QA 關卡**

| 關卡 | 時點 | 重點 |
| --- | --- | --- |
| A | Task 16 | 檔案模式零差異（既有測試未改且綠）、DB 模式事件逐筆相同、旗標組合、`FORCE_MOCK`、匯入冪等（D3 (1) 逐列）、待辦刷新、既有專案遷移、Repository 契約、Alembic、閘門重啟續跑（含歷史只有一筆 run）、用量持久化（整合測試必須實跑） |
| B | F11 | AC8–AC11b（replay 模式；Playwright） |
| C | Task 23 | 預設編制零差異、自訂編制劇本、live 通道不污染、上游截斷標示 |
| D | Task 27 | MVP：quickstart（AC7）、AC7b、AC12–AC26、React 版在 Docker 上的 AC10／AC11 |
| E | Task 31／F13 | plan §12 階段 2 |
| E2 | Task 53 | plan §12 階段 2b |
| F | F15 | plan §12 階段 3 |
| G | F16 | 階段 4 |
| H | F17 | 階段 5 |
| I | Task 51 | 階段 6 |

---

## M0 前置與凍結

- [x] 0. 〔前一輪〕預設引擎改 `langgraph`（c7df159，前一輪 Task 16；已 QA 通過並合併，dev 1478392）。
- [x] 0b. 〔前一輪〕`test_api.py` 輪詢期限改 `time.monotonic()`（b79d1e3，前一輪 Task 17；同上）。
- [x] 0c. 〔Lead〕確認 `feat/anthropic-provider`（A1–A4）已通過 QA 並合併回 `dev`；開兩個 Developer worktree 與 QA worktree（見「分工與分支」）。— done when: 各 worktree 的 `git log -1` 都是合併後的 `dev`。
- [x] 1. 〔BE〕基準：預設引擎與 legacy 各跑兩次全套、特徵化檔一次 — done when: 「結果：」記錄數字；兩種引擎數字不同時停下來問。
- [x] 2. 〔Lead＋使用者〕凍結：使用者核准 plan §4.1、§6、§7（含 D21 的 LLM 欄位）與 §13 的確切套件版本；Status 改 CONFIRMED — done when: plan 這些章節標「FROZEN（日期）」。
- [x] 3. 〔BE〕檔案模式 `tasks.yaml` 互斥：`core/task_watcher.py` 新增 `_tasks_file_lock(path)`（以 `Path.resolve()` 為 key 的 `threading.Lock` 字典）；`write_task_status`、`append_task` 的讀改寫在鎖內；`append_task` 改 `_atomic_dump_yaml`。新增 `tests/test_tasks_yaml_lock.py`：10 執行緒各 append 5 次、另 10 執行緒對 3 個既有任務輪流寫狀態 50 次 → 任務數 53、狀態為各自最後寫入值；對照組把鎖換成 `nullcontext` 跑 20 次至少一次遺失（不到就加到 100 次並記錄）— done when: 新檔通過；全套綠。
- [x] 3b. 〔BE〕`FORCE_MOCK`（D22、AC7b）：`config.is_force_mock()`；`is_mock_mode()` 在其為真時回 True；`get_llm_client` 在任何金鑰檢查前回 Mock；`/api/health` 加 `force_mock`。新增 `tests/test_force_mock.py`：設了 `ANTHROPIC_API_KEY`＋`FORCE_MOCK=true` 時對 anthropic 設定回 `MockLLMClient`，`AnthropicClient.__init__` 被 monkeypatch 成拋錯也不會被呼叫；`true`／`1`／`yes`／大小寫；未設定時三種選擇規則與現在相同。— done when: 新檔通過；`test_config.py`、`test_llm_client*.py` 未改且綠。

## M1 鎖行為（後端）

- [x] 4. 〔BE〕BaseAgent 特徵化：新增 `tests/test_base_agent_characterization.py`（先印出核對再寫死）：成功／失敗的 `AgentResult` 欄位（`execution_time` 只斷言 ≥0）、失敗時 `task.status`、log 檔頭前 7 行鍵名、`max_retries=3`（`retry_wait_multiplier=0`）時 client 呼叫 3 次、A4 之後依 `retryable` 屬性不重試的行為（照實記錄）。`llm_client` 的特徵化已由 anthropic 分支涵蓋，不重複。— done when: 新檔通過。
- [x] 5. 〔BE〕golden mermaid：`tests/fixtures/pipeline_graph_default.mmd`（目前 `draw_mermaid()` 原文）與 `tests/test_pipeline_graph_golden.py` — done when: 通過；「結果：」記錄邊數（應為 20）。

## M2 地基（後端，階段 1a）

- [x] 6a. 〔BE〕依賴與旗標（D2、D5、D6、D23）：`requirements.txt` 加 plan §13 的 1a 套件（Task 2 核准的版本，`==` 釘死；`langgraph-checkpoint-postgres==3.2.1`）；`pip check`。`config.py` 新增 `get_task_store()`（預設 `file`）、`get_database_url()`（錯誤訊息遮蔽密碼）、`get_pipeline_checkpointer()`（預設 `memory`）、`validate_runtime_flags()`（D23 的表）並在 `create_app()` 呼叫。新增 `tests/test_runtime_flags.py`：D23 表每一列一個 case（支援的能建 app、不支援的拋 `ValueError` 且訊息含原因）、`db` 缺 `DATABASE_URL` 的訊息。— done when: 新檔通過；全套數字＝Task 1＋新測試；「結果：」貼 `pip freeze` 差異。
- [x] 6b. 〔BE〕compose 與容器（D10）：postgres 服務（先 `docker pull postgres:17-bookworm` 取得 digest，tag＋digest 同時寫進 compose 與 `backend/tests/integration/images.py`；volume、healthcheck、`127.0.0.1:${POSTGRES_HOST_PORT:-5433}`）；backend：`depends_on` healthy、**移除 `ports`**、環境變數（`TASK_STORE=db`、`PIPELINE_CHECKPOINTER=postgres`、`DATABASE_URL`、`FORCE_MOCK=${FORCE_MOCK:-false}`）、容器內 healthcheck；新增 `compose.expose-backend.yml`；frontend 埠改 `${FRONTEND_HOST_PORT:-...}`（F12 前舊前端仍是 80 埠容器，對外預設 `127.0.0.1:8080:80`）；`backend/scripts/start.sh`（`TASK_STORE=db` 時先 `alembic upgrade head`）並改 Dockerfile CMD；`backend/.dockerignore` 改為 `**/__pycache__/`、`**/*.pyc`；`scripts/acceptance_run.py` 的 `--base-url` 預設改 `http://localhost:8080`；README 的 quickstart 與「直接打 API」段落。— done when: `docker compose config` 中 backend 無 `ports`、postgres 綁 127.0.0.1；加 `-f compose.expose-backend.yml` 後 backend 綁 `127.0.0.1:8001`；`FORCE_MOCK=true docker compose up --build` 後 `/api/health`（經 8080）回 `force_mock: true`（沒有 Docker 就在「結果：」註明交 QA）。
- [x] 6c. 〔BE〕整合測試基礎：`backend/tests/integration/conftest.py`（照 job-agent：session 容器、每測試新 database、無 Docker skip、`CI=true` 失敗）、`test_smoke_postgres.py`（`SELECT 1`）、`pytest.ini`（或 `pyproject`）註冊 `integration` marker，預設執行**包含**它（沒 Docker 時 skip）。— done when: 有 Docker 時 smoke passed、沒 Docker 時顯示 skip 原因。
- [x] 7. 〔BE〕資料表與遷移（plan §4.1，1a 的表：projects、tasks、task_runs、task_run_steps、usage_records、agents、pipelines）：`backend/db/models.py`、`backend/db/session.py`、`backend/alembic.ini`、`backend/db/migrations/`（`env.py` 用同步 psycopg、`include_object` 排除 checkpointer 表）、`0001_initial`。整合測試 `tests/integration/test_migrations.py`：upgrade head、downgrade base、再 upgrade、autogenerate 無差異。— done when: 整合測試通過；單元全套不受影響。
- [x] 8. 〔BE〕Repository 介面與 InMemory 實作（D2；純重構，檔案模式行為不變）：`backend/core/stores/__init__.py`（Protocol：`TaskRepository`、`UsageRepository`、`RunRepository`）、`memory.py`、`file_tasks.py`（`FileTaskRepository` 包裝現有函式）。契約測試 `tests/stores/contract_*.py`（接收 repo factory）＋`tests/test_stores_memory.py`、`tests/test_stores_file.py`（不支援的操作 `pytest.skip`）。— done when: 新測試通過。
- [x] 9. 〔BE〕Postgres 實作：`backend/core/stores/pg.py`（`PgTaskRepository`、`PgUsageRepository`、`PgRunRepository`）；`tests/integration/test_stores_pg.py` 跑同一組契約。— done when: 整合測試通過。
- [x] 10. 〔BE〕Orchestrator 注入 `task_repo`（D2、AC1）：`PipelineOrchestrator.__init__` 加 `task_repo=None`；`_set_task_status` 在 None 時路徑不變。新增 `tests/test_characterization_db_store.py`（InMemory repo 重跑 S1–S12，事件簽章與檔案模式相同、repo 狀態序列等於檔案模式寫入序列；12c 的「先寫狀態再登記閘門」DB 版一個 case）；`tests/integration/test_characterization_pg.py` 對 Pg 跑 S1、S6、S11。— done when: 新測試通過；既有特徵化 28 case 不變。
- [x] 11a. 〔BE〕`core/task_importer.py`（D3 (1)）：純邏輯＋repo，實作表格每一列（唯一鍵、`source_hash`、pending 時更新內容、已開始忽略、檔案 status 忽略、刪除不影響、TODO.md 與 yaml id 衝突）；回傳「新插入且應 enqueue 的任務」清單，不自己 enqueue。`tests/test_task_importer.py`（InMemory；每列 ≥1 個 case）。— done when: 通過。
- [x] 11b. 〔BE〕DB 模式的啟動順序與待辦刷新（D3 (1) 啟動順序、D24、AC2 f、AC7d）：runtime 在 `TASK_STORE=db` 時把 watcher callback 換成「`call_soon_threadsafe` 交回 loop → importer → enqueue」；啟動四步（匯入不 enqueue → in_progress 標 failed → 從 DB enqueue pending → 啟動 watcher 並 `prime()`）；`_worker_loop` 的 `_refresh_from_store`。測試（InMemory）：重啟後同批 pending 只派發一次；in_progress 標 failed（`interrupted by restart`）；佇列中的任務被改標題後 `task:created` 與 PM prompt 用新值；DB 狀態已非 pending 時略過。— done when: 通過；`test_api.py` 等檔案模式測試未改且綠。
- [x] 11c. 〔BE〕DB 模式的任務 REST：`api/tasks.py` 的列表、詳情、建立在 DB 模式走 repo（檔案模式不變）；`NewTaskRequest` 新增可選 `approval`（檔案模式 `append_task` 加有預設值的參數，`none` 時不寫該鍵）；`POST /tasks/{tid}/rerun`、`GET /tasks/export`（可砍）。`tests/integration/test_api_db.py`：API 與改 yaml 兩種建任務 → 跑完 → yaml 逐 byte 與 mtime 不變；UI 建立的任務不寫 yaml；rerun 開新 run。— done when: 通過。
- [x] 11d. 〔BE〕既有專案遷移（D3 (3)、AC2b 的任務部分）：`core/project_migration.py`（`projects` 列不存在時單一交易：建列、任務與狀態、imported 的 `task_runs`、in_progress／awaiting_approval 改 failed）。測試：InMemory 版（四種狀態、TODO.md、id 衝突、交易失敗回滾後下次重試）＋整合版（第二次啟動不再遷移）；以內容與 mtime 驗證檔案未被修改。— done when: 通過。
- [x] 12. 〔BE〕用量持久化（AC6）：`UsageTracker` 新增可選的 `store`（寫穿，**在回傳之前寫入**，確保 `usage:update` 發出時 DB 已有該列）與 `load_from(store)`；介面與既有行為不變。整合測試：記錄、重建 tracker、彙總與 `budget_status` 相同。— done when: `test_usage_tracker.py` 未改且綠；新測試通過。
- [x] 13. 〔BE〕Postgres checkpointer（D7）：`core/checkpointing.py`；runtime startup／shutdown 管理生命週期並注入 runner；學習註記。整合測試：`setup()` 後列出實際表名（寫進「結果：」並更新 Task 7 的 `include_object`）、兩次 `setup()` 冪等。— done when: 通過；AC23 的 grep 符合。
- [x] 14. 〔BE〕閘門重啟續跑（D7、AC5 的流程部分）：`run()` 開頭依 `aget_state` 判斷 resume 或重來；`orch._gate_register`（從 `_gate_enter` 抽出，行為不變）；`runner.resume_waiting`；runtime 恢復流程；學習註記。整合測試 `tests/integration/test_gate_restart.py`：AC5 的事件、client 呼叫次數、交付檔斷言；interrupt 後**立即**關閉再恢復（不穩就改 `durability="sync"` 並記錄）。— done when: 連跑 5 次皆過；特徵化兩模式仍綠。
- [x] 15a. 〔BE〕`HistoryRecorder`（D20）：開 run、步驟、結束；**跨重啟接續**（找最新未結束 run、`seq` 接續）；花費以 `usage_records` 重新彙總（不累加事件數字）；`seats` 快照（M2 期間由「座位提供者」callable 給預設三站，Task 24 接上真實編制）。單元測試（InMemory）：done、failed、rework、閘門 reject、花費＝usage 加總、重建 recorder 後接續同一 run、`task:created` 時舊的未結束 run 標 superseded；整合測試：AC5 的「只有一筆 run、seq 連續、花費含重啟前」。— done when: 通過。
- [x] 15b. 〔BE〕歷史 API：`GET /api/projects/{p}/history`（兩種模式；篩選、分頁、counts、`stale`）、snapshot `history_counts`、任務詳情 `runs` 與 `agent_outputs`（`deliverables.py` 新增 `read_agent_outputs`）。測試（InMemory＋整合：重建 runtime 後仍可列出）。— done when: 通過。
- [x] 16. 〔BE〕`EventBus` 介面（D8）：`core/event_bus.py`（`InProcessEventBus`）；runtime 的 forwarder 改經 bus（recorder 在 bus 之前）；`devops:alert` 仍 `broadcast_all`。— done when: `test_api.py`、`test_ws_manager.py` 未改且綠。

> **QA 關卡 A**（整合測試必須在有 Docker 的環境實跑）。

## M3 React 舞台（前端，階段 1b；F1 可在凍結前開始，F2 起需 Task 2）

- [x] F1. 〔FE〕骨架（D11、D14）：`web/` 以 Vite React-TS 範本建立後整理：`tsconfig` strict、`vite.config.ts`（proxy `/api`、`/ws` 到 `VITE_BACKEND_URL` 或 `localhost:${BACKEND_HOST_PORT:-8001}`，plan §11.3）、Vitest（jsdom、jest-dom setup）、scripts（`dev`、`build`、`preview`、`typecheck`、`test`、`e2e`）、`src/styles/tokens.css`（照抄原型色票與深色模式三段）、`base.css`、空的 `App`。安裝 plan §13 的 1b 套件（Task 2 核准的版本；Playwright 只裝 chromium）。README 前端段落寫明「舊 `frontend/` 已凍結」。— done when: `typecheck`、`test`（一個 render 測試）、`build` 成功；`git diff --stat -- frontend` 無輸出。
- [x] F2. 〔FE〕型別與 replay 腳本：`src/types/events.ts`、`src/types/api.ts`（依凍結的 §6、§7，含 `llm:updated`、AgentView 的 `llm`／`effective_llm`、snapshot 的 `force_mock`／`llm`）；`public/replay/default-run.jsonl`（snapshot → 一張任務經 pm/swe/qa、phase、一次 QA 退件、after_qa 閘門、usage）、`custom-lineup.jsonl`（designer＋security、`agent:joined`、`pipeline:pending`、`llm:updated`）、`crowded.jsonl`（8 席）、`history.json`（30 筆 HistoryItem，含已被刪除 agent 的座位快照）；`src/net/guards.ts`（執行期型別檢查）與測試：每個 fixture 每行都通過 guard。— done when: `test`、`typecheck` 通過。
- [x] F3. 〔FE〕reducer（D12）：`state/reducer.ts`、`state/deskMachine.ts`、`state/selectors.ts`，移植舊 `frontend/js/state.js` 的正規化與計數。測試：每種事件 ≥1；snapshot 重建；亂序；rework 目標進 reject；閘門 waiting；cheer 計時（注入 `now`）；`usage:update`；`llm:updated` 更新各桌 effective 模型；整份 `default-run.jsonl` 餵完的最終狀態快照。— done when: 通過。
- [x] F4. 〔FE〕連線層：`net/socket.ts`（指數退避重連）、`net/replay.ts`、`net/api.ts`（typed，`fetch` 可注入）、`state/liveText.ts`、`state/FactoryProvider.tsx`、`?project=`、`?replay=`。測試：重連退避（假計時器）、replay 依 `t` 排程、api 錯誤轉 `{detail, errors}`、liveText 訂閱。— done when: 通過；`?replay=default-run` 時 console 無錯誤。
- [x] F5. 〔FE〕舞台元件（D13）：`Stage`、`Floor`、`Desk`（名牌旁的模型徽章：Opus／Sonnet／Haiku／Fable／Mock，`mock_reason` 非空時加提示）、`Avatar`（6 種造型）、`Tray`、CSS Modules（原型 keyframes）、`useReducedMotion`、`lib/layout.ts`、`lib/colors.ts`。測試：桌數與順序、`data-state`、6 種造型、徽章文字、layout 純函式（375／1280 × 3／8／24 桌）。— done when: 通過；replay 下與原型並排目視一致（截圖附回報）。
- [x] F6. 〔FE〕便條飛行：`lib/notePath.ts`、`hooks/useNoteFlight.ts`（FLIP＋`element.animate`；reduced motion 直接定位；resize 重新定位）、`Note`。測試：notePath（預設、C2 退件回 swe、閘門 reject）、座標計算純函式。— done when: 通過。
- [x] F7. 〔FE〕泡泡與桌上閘門：`Bubble`（`lib/typewriter.ts`、reduced motion 一次輸出、只顯示最後兩行；MVP 只有 phase 文字）、`GateControls`（可以／重做＋意見、送出中鎖定、409「這張已經不在等你了」、replay 送假事件）。測試：點擊與鍵盤、api 參數、409。— done when: 通過。
- [x] F8. 〔FE〕新增／移除 agent：`AddAgentForm`（plan §4.2 的欄位與限制，另有「模型：跟專案預設／Mock／Claude …」選單）、`Bench`（回座、刪除自訂）、桌上「×」（`PUT /pipelines/main`）、202 標記、`agent:joined` 的 hello。測試：表單驗證、API 呼叫（含 `llm` 欄位）、202 標記。— done when: 通過。
- [x] F9a. 〔FE〕`Header`（專案選擇、`[MOCK MODE]`／`force_mock`／缺金鑰原因、連線狀態、「模型」選單——切到 Claude 前確認對話框「會產生費用」、呼叫 `PUT /settings`、202 時標「下一張開始」）、`StatsBar`（完成、重做、進行中、今日花費）、`ConnectionBanner`、`Toasts`。測試：每個元件 ≥1 互動測試；模型選單的確認對話框與 API 參數。— done when: 通過。
- [x] F9b. 〔FE〕`TaskForm`（「派一張任務」；核准時機選項「不用」「做完後先給我看」「全部通過後給我看」→ `none`／`after_swe`／`after_qa`，AC11b）、`TaskDetail`（log、交付檔下載、核准、各 agent 產出、執行紀錄）。測試：選項文字與送出值、詳情各分頁。— done when: 通過。
- [x] F9c. 〔FE〕`DevOpsDrawer`（機房按鈕、紅點、critical toast）、`Sheet`（≤640 px 全螢幕、返回、Esc、焦點鎖定）。測試：Sheet 鍵盤與焦點、警示分級。— done when: 通過；plan §11.7 每列在 replay 下可操作（回報逐列列出）。
- [x] F10. 〔FE〕便條牆（D20）：`NoteWall`（點匣子開啟、5 種狀態篩選、每頁 50、載入更多、點卡片開 `TaskDetail`、已刪除 agent 以座位快照顯示）。— done when: 通過。
- [x] F11. 〔FE〕行動版、a11y 與 Playwright（plan §11.5、§11.6、AC10）：精簡模式、≤520／≤640 斷點、觸控區 ≥44 px、`aria-live`、safe-area；`playwright.config.ts`（chromium、`vite preview`）、`tests/e2e/smoke.spec.ts` 覆蓋 AC10 a–f。— done when: `npm run e2e` 全過。

> **QA 關卡 B**。

## M4 動態編制（後端，階段 1c）

- [x] 17. 〔BE〕`backend/models/lineup.py`（plan §4.2）：`LOOKS`、`AGENT_ID_RE`、`RESERVED_IDS`、`Seat`、`Lineup`、`DEFAULT_LINEUP`、`BUILTIN_SEATS`、`AgentView`（含 `llm`、`effective_llm`）、`validate_agent_fields`、`derive_agent_id`、`validate_lineup`、`validate_llm_choice`（D21 白名單；`api_key_env` 出現即錯）。`tests/test_lineup_model.py`：id 合法 5 例、不合法 ≥10 例、display_name 控制字元、derive、validate_lineup、validate_llm_choice（白名單、未知 model、provider 非 mock／anthropic、帶 `api_key_env`）；白名單每個 model 在 `MODEL_PRICES` 有價格。— done when: 通過。
- [x] 18. 〔BE〕`LineupRepository`（D4）：Protocol＋InMemory＋Pg（表已在 0001）；`core/lineup_yaml.py`（`agents` 表沒有該專案列時從 `agents/*.yaml` 匯入——含 D21 的 LLM 對應表與 `migration_notes`；`export_yaml`；`import_yaml` 整份取代、全部合格才寫）。契約測試兩種實作；YAML 來回測試；LLM 對應表每列一個 case；匯入不修改 yaml（mtime 與內容）。— done when: 單元與整合測試通過。
- [x] 19. 〔BE〕`CustomAgent`、`parse_verdict`、上游截斷、Mock 角色（D17、plan §4.4、AC15、AC26）：`agents/custom_agent.py`（含 `truncate_upstream` 與截斷標記）；`llm_client.py` 的 `role_key`、`make`／`check` renderer、`MOCK_CHECK_FAIL_FIRST`、`get_llm_client(..., mock_role_key=None)`。`tests/test_custom_agent.py`（截斷：未超過時 prompt 逐字不變、超過時有標記且 log 檔含該行）、`tests/test_verdict.py`（≥10 case 含 injection）；自訂 agent 設成 anthropic 時以假 SDK 物件跑一次。— done when: 通過；Task 4 與 anthropic 分支的特徵化測試未改且綠。
- [x] 20. 〔BE〕路由工廠（plan §5.3）：`make_seat_router`、`make_gate_router`、`make_rework_router`、`*_paths`、`gate_seat_index`、`prev_maker`；`route_after_*` 不動。`tests/test_lineup_routing.py`：與 `route_after_*` 的等價表、C1–C6 分支表、預設 path_map、含 `-` 的 node 名稱可 compile 與 `draw_mermaid`（§15 待驗證項）。— done when: 通過。
- [x] 21. 〔BE〕`build_lineup_graph`（plan §5.1、§5.2）：自訂 seat node、內建 node 的 context 擴充、`_enter_rework(..., station=...)`、graph 快取、`with_phases` 先直接回傳 node。— done when: golden、特徵化（兩模式、兩引擎）、shape、routing 全綠；`core/pipeline.py` 的 diff 只有 `_enter_rework` 參數與 Task 10／11b／14 的改動。
- [x] 22. 〔BE〕Orchestrator 編制（D17、AC14、AC18）：`lineup`、`extra_agents`、`in_flight_task_id`、`request_lineup`、`_pending_lineup`（同步 `pipelines.pending_seats`）、legacy 收到非預設編制時改用預設並 warning。`hud_harness.py`（`ScriptedCustomClient`、`make_lineup`）與 `tests/test_dynamic_lineup.py`（plan §9 C1–C6：先印出、逐行核對錨點、再寫死；`request_lineup` 的 now／next_task）。— done when: 通過；legacy 下動態劇本以 skipif 標示。
- [x] 23. 〔BE〕live 通道與 `agent:phase`（D16、AC13、AC24）：`on_live_event`、`_emit_live`、編制事件、`with_phases`、`phase_text()`、driver 的多 stream mode；學習註記。`tests/test_live_events.py`：有／無 live 時 `on_event` 相同（S1、S2、S6、C2）、每站 3 個 phase、verdict 欄位、只用 updates 時 writer 不拋錯（§15 待驗證項）、`phase_text` 表格、編制事件 data 形狀。— done when: 通過。

> **QA 關卡 C**。

## M5 API、LLM 選擇、整合、切換前端（階段 1c）

- [x] 24. 〔BE〕Runtime 接線（AC21）：（2026-11-23 追加：啟動時在 `restore_gate` 之後讀 DB 的 `pipelines.pending_seats`，有值就呼叫 `request_lineup`（D17 裁定：有續跑任務時延後）；先建 `projects` 列再匯入編制（migration_notes 才不會遺失）；`request_lineup` 一律傳真的 `roster=`；API 不另寫 seats（orchestrator 已寫）。另：`PgUsageStore.add` 改 `await asyncio.to_thread(...)`，同步 engine 加 keepalives／`tcp_user_timeout`，寫入失敗保留紀錄並補寫，使 D20「`usage:update` 前 DB 已有該列」在失敗時仍成立；見 progress 2026-11-23）DB 模式下 roster 與編制讀 `LineupRepository`、建 `CustomAgent`、`on_live_event` → `EventBus`、`LiveState`、recorder 的座位提供者接真實編制、snapshot 新 key（`engine`、`task_store`、`force_mock`、`agents`、`pipelines`、`live`；`llm` 由 Task 25b 填）。`tests/test_runtime_lineup.py`（InMemory）：snapshot 既有 key 與值和改動前錄的相同、新 key 正確。— done when: 通過；`test_api.py` 未改且綠。
- [x] 25a. 〔BE〕REST：agents 與 pipelines（plan §7.1、AC16–AC19）：`api/agents.py`（agents CRUD 含 `llm` 欄位、export／import、pipelines）。`tests/test_api_agents.py`（InMemory）＋`tests/integration/test_api_agents_pg.py`：所有 422／409（含 `api_key_env`）、legacy 或檔案模式 409、202 延後、WS 收到 `agent:joined`／`pipeline:updated`、不合格輸入時 DB 無殘留。— done when: 通過。
- [x] 25b. 〔BE〕LLM 選擇（D21、AC25）：`resolve_llm` 純函式；`GET`／`PUT /settings`；設定或 agent 的 `llm` 變更時重建 agent 實例並走 `request_lineup`（200／202）；`llm:updated` 事件；snapshot `llm`；staffing 之後會用的 `project_llm_client()` helper。測試：`resolve_llm` 表格（agent／project 來源、四種 `mock_reason`）、PUT 後下一張任務以假 SDK 物件驗證送出的 `model`、個別指定不受影響、202 時機、缺金鑰時 effective 為 Mock。— done when: 通過。
- [x] 26. 〔BE＋使用者〕Docker 實跑與錄製（**`FORCE_MOCK=true`**）：`FORCE_MOCK=true docker compose up --build` → 確認 `/api/health`（經 8080）`force_mock: true` → 用 curl（經 8080）建 check 型自訂 agent（`MOCK_CHECK_FAIL_FIRST=true`）、把專案預設 LLM 設成 `claude-sonnet-5-5`（驗證畫面與 snapshot 顯示 `mock_reason: force_mock`，實際不呼叫）→ 建兩個任務（一個 after_qa）→ `backend/scripts/record_ws.py`（base URL 預設 `http://localhost:8080`；閘門先 reject 再 approve）錄事件 → 讓一個 after_swe 任務停在閘門時 `docker compose restart backend`，確認續跑且歷史只有一筆 run → 轉成 replay 格式交 Lead（給 FE 放 `web/public/replay/recorded-mvp.jsonl`）。只用 `projects/hud-accept/`，結束後刪除。— done when: 錄到 `agent:phase`、`agent:joined`、`llm:updated`、自訂 station 的 rework、閘門、終止事件；重啟後閘門續跑成功；`GET /history` 在重啟後仍有資料。
- [x] F12. 〔FE〕接真後端並切換（D14、AC22）：（2026-11-23 追加，可先做：crowded fixture 加短名 agent，讓精簡模式徽章 `pointer-events:none` 有 e2e 覆蓋；重連後若有閘門在等，公告「有 N 張在等你點頭」）跑 `recorded-mvp.jsonl` replay 並修正落差（落差若在後端，回報 Lead，不改後端）；`web/Dockerfile`（多階段、釘 digest）、`web/nginx.conf`（8080、`/api`、`/ws`、SPA fallback）；**同一個 commit**：刪除舊 `frontend/` 全部檔案、`git mv web frontend`、改 `docker-compose.yml` 的 frontend 服務（Lead 授權；`127.0.0.1:${FRONTEND_HOST_PORT:-8080}:8080`）、更新 README。— done when: `git ls-files frontend` 只有 React 專案檔；`FORCE_MOCK=true` 的 Docker 上 AC10 與 AC11 通過。
- [x] 26a. 〔BE＋FE〕關卡 D 修正（2026-11-24）：(1) 依 D17 新裁定，pending 編制在進行中任務結束時套用（下一張開頭仍保留套用作保險），測試：移除進行中 agent → 任務結束後立即收到 `agent:left`、`pipeline:updated`，沒有下一張任務也一樣；閘門續跑中的延後規則不變；(2) 新增 conftest autouse fixture 清掉 `FORCE_MOCK`（不改既有測試檔），在 shell 設了 `FORCE_MOCK=true` 時全套仍綠；(3) 任務詳情 status history 顯示 agent 顯示名稱（例如「資安把關」）而非 id；(4) 完成匣 aria-label 含失敗數；(5) README 6 處（OpenAI／Gemini 只是佔位、模型改用畫面選單、DB 模式不回寫 tasks.yaml、本機開發 port、測試數量、目前狀態），並寫明 `e2e:live` 需乾淨專案。— done when: 兩種引擎、integration、vitest、e2e 全綠；QA 複驗 PASS。
- [x] 26b. 〔BE〕Mock 節奏（plan D17「Mock 節奏」，2026-11-24 驗收時發現）：`MOCK_STEP_DELAY_MS`（程式預設 0、compose 預設 1500）；Mock 每站回傳前非阻塞等待；README／`.env.example` 說明。測試：設定值時 Mock 呼叫至少等那麼久且不阻塞 loop（同時另一個 coroutine 能前進）、預設 0 時不等、真實 client 不受影響、compose 傳入變數。— done when: 兩種引擎、integration 綠；FORCE_MOCK Docker 上一張任務各站間隔約 1.5 秒。
- [x] 26c. 〔BE〕QA／SWE prompt 告知「這個環境無法執行程式」（2026-11-26 使用者核准，起因：真實 Sonnet 跑 payment-guardian 時 QA 因缺執行證據連退 4 次）：只改送給真實 LLM 的文字，Mock 輸出逐字不變；句子放在單一常數，之後執行站存在時可拿掉。— done when: 假 SDK 物件驗證 QA、SWE、自訂 check 收到該句；golden／特徵化測試未改且綠。
- [x] 26d. 〔DevOps〕GitHub Actions `ci.yml`（2026-11-26 使用者核准；參考 `~/personal_workplace/cube_test/.github/workflows/ci.yml` 的結構）：依變更路徑分流；後端兩種引擎單元測試＋Testcontainers 整合測試；前端 typecheck、vitest、build、離線 e2e；Docker 映像檔建置與 compose 設定檢查；機密掃描；actionlint；actions 釘 commit SHA；`permissions` 最小化；全程 `FORCE_MOCK=true`、不使用任何 API 金鑰。Claude 相關 workflow 不在本任務（repo 公開、CI 穩定後另議）。— done when: 本機以 actionlint 通過、各 job 指令在本機實跑通過；push 後第一次在 GitHub 上全綠（push 需使用者確認）。
- [x] 27. 〔Lead＋使用者〕MVP 驗收：Lead 把兩分支合到 `feat/live-action-hud`（不 push、不進 dev）；乾淨環境 quickstart（AC7）；使用者在 `FORCE_MOCK=true` 下操作：新增設計師與資安、派任務、桌上 reject／approve、移除進行中的 agent、切換模型（看到「實際以 Mock 執行」）、閘門中重啟、手機寬度操作、看便條牆。〔使用者〕同意、會產生費用（選做）：取消 `FORCE_MOCK`，把專案預設設成 `claude-haiku-5-5`，跑一張任務確認真實呼叫與花費顯示。— done when: spec AC1–AC26 每條都有證據（測試名稱或截圖）；使用者決定進入階段 2。

> **QA 關卡 D**（MVP 結束）。

## M6 階段 2：token 串流（Mock＋Anthropic）

- [x] 28. 〔BE〕`LLMClient.stream` 基底與 `MockLLMClient.stream`（D15；經過 `self.call`、8 字元一塊、`MOCK_STREAM_CHUNK_DELAY_MS`）。測試：拼回等於 `call`、`last_usage` 相同、覆寫 `call` 的 scripted client 經 stream 仍生效。— done when: 通過；特徵化綠。
  - 結果：`LLMClient.stream` 基底（`yield self.call(...)`）、`MockLLMClient.stream`（經 `self.call`、`STREAM_CHUNK_CHARS = 8`、只在兩塊之間等 `MOCK_STREAM_CHUNK_DELAY_MS`）；`config.get_mock_stream_chunk_delay_ms`（與 `MOCK_STEP_DELAY_MS` 共用解析 `_non_negative_ms`，原函式行為與警告文字不變）；`.env.example`、README 各一行。新檔 `tests/test_llm_stream.py`（13）：五種角色拼回等於 `call`、`last_usage` 相同、每塊 8 字；覆寫 `call` 的 `ScriptedClient` 經 stream 仍生效、例外在第一塊前拋出；基底一塊；塊間等待次數；`MOCK_STEP_DELAY_MS` 仍只等一次；不合格值為 0 且只警告一次。單元 2007（langgraph）／1751（legacy）全綠，特徵化與禁改檔未動。
- [x] 29. 〔BE〕`AnthropicClient.stream`（D15）：**先讀已安裝 anthropic SDK 的原始碼**，把 `messages.stream`／`beta.messages.stream` 的參數、`text_stream` 的內容（是否排除 thinking）、`get_final_message()`、fallback 在串流中的表現、串流中途的例外型別寫進「結果：」，與 plan §15 不符就停下來問。實作沿用 `_build_request`、stop_reason 檢查、`_usage_from`。測試用假 SDK 物件：參數逐 key、refusal／max_tokens 在部分輸出後拋出、usage 加總、不連網。— done when: 通過。
  - 結果：讀 anthropic 2.8.0 原始碼——(1) `messages.stream`／`beta.messages.stream` 收同一份參數，回傳 `MessageStreamManager`（`with` 進去得到 `MessageStream`），我們傳 `_build_request` 的結果逐 key 相同；(2) `text_stream` 只取 `content_block_delta` 且 `delta.type == "text_delta"`，**不含 thinking**（一般與 beta 版皆然）；(3) `get_final_message()` 先 `until_done()` 讀完再回累積的 message；(4) **server-side fallback 在串流中**：被拒模型的部分輸出已送出，接著一個 `fallback` content block（無 delta），再接 fallback 模型從頭的回答；`refusals-and-fallback` 指南說部分輸出要當不完整丟棄——**與 plan 假設（拼回＝答案）不符，已停下來問，使用者裁定「在 fallback 處重設」，寫入 plan D15**；(5) 串流中途的 `error` 事件由 `_make_status_error` 轉成 `APIStatusError`（串流 HTTP 200，`_mark_non_retryable` 不標，仍可重試），連線中斷為 `httpx` 例外原樣拋出。實作：`STREAM_RESET` 哨兵、`AnthropicClient.stream`（讀事件、`fallback` 送 reset、只轉 `text_delta`、結束後與 `call` 相同的 usage 先記與 stop_reason 檢查、例外沿用 `_mark_non_retryable`）、`_text_after_fallback`；`call`／`_text_from` 不變（`test_anthropic_client.py` 釘住）。新檔 `tests/test_anthropic_stream.py`（16，假 SDK、不連網）：四個模型的端點與參數逐 key、只有 text、usage 在結束後且含 cache、fallback 中途 reset 且 reset 後文字＝最終答案、fallback 在最前、Mock 不 reset、refusal／max_tokens／其他 stop 在已送出的片段之後拋出且 usage 已記、沒有文字、只有 fallback 前的文字、中途 error 可重試且關閉串流、開啟時 400 不重試、提早停止會關閉。單元 2023（langgraph）／1767（legacy）全綠。
- [x] 30. 〔BE〕`BaseAgent.run(..., *, on_token=None)`、`_run_station(..., *, on_token=None)`（只在非 None 時傳）。測試：有／無 sink 的 `AgentResult` 相同；第一次嘗試失敗時 sink 收到 attempt 1、2；（Task 29 追加）stream 送出 `STREAM_RESET` 時 sink 收到 reset，答案只取最後一個 reset 之後的文字。— done when: 通過。
  - 結果：sink 介面 `on_token(kind, value)`（plan 未定，本任務定）：`TOKEN_ATTEMPT`＋第幾次嘗試（整個 run 累計，1、2…）、`TOKEN_TEXT`＋片段、`TOKEN_RESET`＋None；sink 在跑 agent 的執行緒被呼叫，拋例外只記 log 不影響結果。`BaseAgent.run` 成為薄包裝（設定 sink、`finally` 清掉，再呼叫原本的本體 `_run`）；`_call_and_count` 有 sink 時改走 `_stream_attempt`（答案＝最後一個 reset 之後的片段），沒有 sink 時路徑不變；重試、用量逐次計算不變。`_run_station(..., *, on_token=None)` 只在非 None 時傳給 `agent.run`（舊簽章的測試替身照舊）；`RunAgent.run` 接受並忽略。新檔 `tests/test_agent_tokens.py`（9）：PM／SWE／QA 有無 sink 的 `AgentResult` 相同且真的分片；第一次嘗試失敗時 sink 收到 attempt 1、2，第一次沒有片段；reset 丟棄前段、答案與用量與無 sink 相同；sink 拋例外不影響；沒有 sink 時不呼叫 stream、sink 隨 run 結束清掉；`_run_station` 只在給了 on_token 時傳；`RunAgent` 接受參數。單元 2032（langgraph）／1776（legacy）、pg 整合 142 全綠，禁改檔與特徵化測試未動。
- [x] 31. 〔BE〕token pump 與 `agent:token`（D16）：thread-safe queue、可注入時鐘、節流、上限、`final`／`truncated`。`tests/test_token_events.py`：事件數 ≤40、`seq` 遞增、`final` 恰一、拼接等於輸出（未截斷）、`on_event` 不變；Mock 與假 Anthropic 各一；（Task 29 追加）假 Anthropic 中途 fallback：送一則帶 `reset` 的 `agent:token`，其後拼接等於輸出。— done when: 通過。
  - 結果：`core/token_pump.py` 的 `TokenPump`（純類別、可注入時鐘；sink 只往 `queue.SimpleQueue` 放，event loop 上 `drain()`）：160 字或 100 ms 送一則（帶出全部等待中的文字）、每次執行最多 40 則且最後一格留給 `final`、超過上限丟棄並在 final 標 `truncated`（此時 final 不帶文字）、新 attempt 丟棄失敗那次未送的文字、reset 立即送一則 `reset: true`、`final` 恰一（agent 沒呼叫到 LLM 時不送）。`with_phases` 在有 live 監聽者**且** `stream_tokens` 時改走 `_pumped`：註冊 sink、每 50 ms drain、node 結束後送 final（在最後一個 `agent:phase` 之前）；PM／SWE／QA／自訂座位經 `_token_kw` 把 sink 交給 `_run_station`，執行站不串流。**與 plan 的偏差（已問使用者）**：既有禁改測試（`test_live_events.py` 斷言 live 只有 phase、`test_llm_selection.py` 的假 SDK 只有 `create`）→ 串流改為選用：`PipelineOrchestrator(stream_tokens=False)`，runtime 依 `LIVE_TOKENS`（程式預設關、compose 預設 `true`；`.env.example`、README）。`agent:token` data 多一個 `reset` 鍵。新檔 `tests/test_token_events.py`（14）：pump 的字數／時間節流、final 恰一且之後無事件、40 則上限與 truncated、新 attempt、reset、沒呼叫 LLM 不送、跨執行緒；端到端（Mock）：三站都串流且拼接＝輸出、`seq` 遞增、final 恰一、`on_event` 簽章與不串流時相同；token 介於 thinking 與 output phase 之間；長答案節流且不超過 40；假 Anthropic（`messages.stream`）拼接＝輸出；fallback 中途有 reset、其後＝輸出；`stream_tokens` 關時 live 只有 phase 且不呼叫 stream；`LIVE_TOKENS` 解析。單元 2046（langgraph）／1784（legacy）、pg 142 全綠。Docker（`FORCE_MOCK=true`、`LIVE_TOKENS=true`）重跑 task-002：PM／SWE／QA 各有 `agent:token`、final 各一、執行站沒有。
- [x] F13. 〔FE〕`agent:token` 進 `liveText`、新 `attempt` 清空、（Task 29 追加）`reset` 也清空、error 時標「中斷」、reduced motion 每 500 ms 更新；`public/replay/tokens.jsonl`。— done when: 測試通過。
  - 結果：`liveText` 的 token 文字與打字機分開（原本 `applyToken` 寫進同一個 key，會被打字機的 `set`／`clear` 覆蓋）：新的 `TokenView`（task、attempt、seq、text、final、truncated、interrupted）、`tokens()`／`useTokens`、`applyToken`（另一個任務、新 attempt 或 `reset` 重來，重複或過時的 seq 丟棄）、`interruptTokens`、`startTokens`（只清別的任務或已結束的那段；live 與一般通道彼此不保證順序，所以同一趟先到的 token 保留）。`FactoryProvider`：`station:update working` → `startTokens`、`error` → `interruptTokens`。`Bubble`：桌子工作中且有 token 文字時顯示其最後幾行（取代 phase 文字；螢幕閱讀器仍讀 phase 文字），失敗後保留並加「（中斷）」，`truncated` 加「…（以下省略）」；reduced motion 時經新 hook `useThrottled` 每 500 ms 更新整段。型別與 guard 接受 `reset`。`docker-compose.yml` 傳 `MOCK_STREAM_CHUNK_DELAY_MS`（預設 10：15 時 QA 的 Mock 回答約 37 則會碰到 40 則上限而被截斷；README、`.env.example`）。`public/replay/tokens.jsonl`：真後端（Docker、`FORCE_MOCK`、`LIVE_TOKENS`、chunk 10 ms）錄的 task-002，PM 10／SWE 7／QA 28 則、各一個 final、無截斷。測試：`liveText.test.tsx`（既有 3 個改讀 `tokens()`，另加 reset／另一任務／中斷與 startTokens／`useTokens`）、`BubbleTokens.test.tsx`（7）、`tokensReplay.test.ts`（3）、replay fixture 檢查；e2e `tokens.spec.ts`（QA 泡泡串流且文字變長、task-002 落進完成匣、console 乾淨），AC10 a 清單加入 `tokens`。typecheck 綠、vitest 57 檔 675、e2e 60、後端單元 2046 全綠。Docker 實看：PM 先打出「思考中…」約 1.5 秒（Mock 步調），接著泡泡轉為串流文字約 0.9 秒，然後回到 idle。

> **QA 關卡 E**。
>
> 結果（2026-12-24）：FAIL → 已處理（使用者：「照你的建議修，F3 選拉長到 0.5 秒，修完 push」）。F1（主要）：後端 `station:update error` 在 `_run_station` 內送出，早於 pump 的最後幾則 token（final 在 node 回傳後才寫），前端 `applyToken` 重建時把 `interrupted` 蓋回 false，真實失敗時「（中斷）」永遠不出現——`liveText` 改為依「這一趟失敗的任務」黏住中斷標記（`interruptTokens(key, taskId)`，到下一個 `startTokens` 或 snapshot 為止），三種到達順序都有測試。F2（測試缺口）：`FactoryProvider` 的 `startTokens`／`interruptTokens` 接線刪掉時 vitest 全過——補 provider 層測試（後端真實順序、退件重做第二趟從 seq 1 開始）。F3：節流 100 ms → 500 ms（plan D16 已改；160 字與 40 則不變）。F4：已無空格時的 reset 改由 final 帶 `reset: true`，被拒模型的文字不會留在泡泡上。F5：`BaseAgent.run` 結束清 sink 補測試；pump reset 分支清 `_truncated` 是死碼（有空格時不可能已截斷），移除。修正後：單元 2050（langgraph）／1788（legacy）、pg 142、vitest 681、e2e 60 全綠。
>
> 補（2026-12-28，實際看畫面）：截圖抓到自動測試沒發現的兩個顯示錯誤——(1) 答案停在空行時，失敗的泡泡只剩「（中斷）」（空行佔滿三行）→ 串流文字略過空行；(2) 長句折行後 line-clamp 留前三行，最新的字與「…（以下省略）」被裁掉 → 改為靠底、裁掉開頭。`tokens.spec.ts` 加 4 個量實際版面的測試（中斷／截斷 × 1280／390）。截圖由另一個 agent 驗證（桌機、手機各三輪）通過。vitest 682、e2e 64 全綠。
>
> 補二（2026-12-28，使用者同意）：同一批截圖看到的四個問題——（中斷）／（以下省略）在窄泡泡斷成兩行 → 標記不斷行；便條蓋住桌子的 × → 桌上落點上移；便條蓋住完成匣的數字與「失敗 n」→ 落點改在托盤下緣、托盤下方留 18 px；有任務時統計列變高、頁面跳動 → 統計項一律 44 px 高。`tokens.spec.ts` 再加 13 個量版面的測試（1280／768／390／320），在修正前的樣式上會失敗。截圖驗證三輪後通過。維持現狀：便條落下時約 0.1 秒經過數字上方、通知暫時蓋住右下角。vitest 682、e2e 77 全綠。

## M6b 階段 2b：重啟後從中斷的那一站接著跑（plan §12）

- [x] 52. 〔BE〕交付檔冪等（前置）：`core/deliverables.py` 新增以 `(task, station, run_no, attempt)` 決定檔名的寫法（**本任務可改 `deliverables.py`**，舊函式保留供檔案模式與既有測試）；DB 模式的 seat node 改用新寫法。測試：同一 `(station, run, attempt)` 寫兩次檔案不增加；檔案模式既有交付檔測試未改且綠。— done when: 通過。
  - 結果：`write_deliverable_at(..., sequence)`（先清掉同一序號、同一 agent 的檔再寫，第二次答案的程式碼區塊較少也不留舊檔）、`last_sequence`、`sequence_of`；`write_deliverable` 不變。**檔名仍是 `NN_<agent>.md`**（特徵化、下載與詳情頁都靠它），`(task, station, run, attempt)` 由序號代表：每次執行開始時記下磁碟上的最大序號（state `deliverable_base`，只在 DB 模式），座位的序號＝基準與本次已交付檔（state `deliverables`）的最大值＋1——只看 checkpoint 裡的 state，所以重做同一趟必得同一序號。五種座位都帶。新檔 `tests/test_deliverables_idempotent.py`（5）：寫兩次不增加、只取代自己的檔、檔名與舊寫法相同、退件與第二次執行的檔名與檔案模式逐字相同。
- [x] 53. 〔BE〕續跑：啟動時 in_progress 任務若 checkpoint 的 `next` 為 seat node 就 `astream(None, config)` 續跑（否則照 MVP 標 failed）；歷史步驟標「重啟後重做」、新的 `usage_records`；學習註記（`durability`、pending writes、`astream(None, ...)`、與 interrupt 恢復的差異）。整合測試：SWE 執行中關閉 runtime → 重啟 → PM 不重跑、SWE 重跑一次、任務 done、交付檔無重複、歷史一筆 run、花費含兩次 SWE。— done when: 連跑 5 次通過。
  - 結果：`PipelineGraphRunner.restore_seat`（checkpoint 唯一待跑的 node 是座位才續跑；答案已存、只差 checkpoint 時直接套用不重問）、`run()` 對續跑任務 `astream(None, config)`、`PipelineOrchestrator`／`ProjectPipelines.restore_interrupted`（依 checkpoint 的線分派、排在佇列之前、等待中的編制變更不先套用）、runtime `_recover_in_flight`；`HistoryRecorder.mark_redone` 在該站的步驟加 `note`「重啟後重做」（不改資料表與事件；詳情頁本來就顯示 note）。學習註記：`.next`／`.tasks` 的差別、`astream(None)`、與閘門恢復的差異、`durability`、重做時的冪等。**刻意不做**：執行站（run 座位）被打斷仍標 failed——禁改測試 `test_execution_restart_real.py` 釘住此行為，要改須先問使用者；停在兩站之間（intake、rework、閘門進出、done／fail）也照 MVP 標 failed，因為那些 node 自己寫狀態、發事件，可能只做了一半。**花費**：呼叫中途被砍的那次沒有用量回報，無從計入；已回報用量才被砍的會計兩次。新檔 `tests/test_station_resume.py`（11）、`tests/integration/test_station_resume_pg.py`（3，真 Postgres；含第二條線），連跑 5 次全過。

- [x] 53b. 〔BE＋runner〕執行站被打斷也接著跑（使用者 2026-12-28 決定）。
  - 結果：`restore_seat` 不再排除 run 座位；從 checkpoint 裡的檔案清單重建工作區、開新沙盒、整站重跑，同樣受 `MAX_RESUMES` 與預算暫停限制。runner 的 `POST /v1/workspaces` 多一個選填 `owner`（專案／任務／座位），同一個 owner 的舊沙盒先刪，不佔名額；接續的任務最多等 runner 60 秒。`test_execution_restart_real.py` 不必改：它用記憶體 checkpointer，重啟後沒有進度可接，照舊標 failed（Task 53 說它釘住此行為，並不準確）。新檔 `test_execution_resume_real.py`（真 runner、真 Postgres、SIGKILL：只砍 backend；兩者都砍、runner 晚回來）、`test_run_station_resume.py`、`runner/tests/test_workspace_owner.py`。runner 自己在指令執行中掛掉而 backend 還活著時，仍以 `error` 結束。

> **QA 關卡 E2**。
>
> 結果（2026-12-28）：FAIL → 已修，每項都有回歸測試。F1（退步）：恢復某張任務時出錯使整個專案停擺 → 逐張捕捉，只有那張標 failed。F2（退步）：交付檔資料夾讀不到時任務失敗 → 退回舊的編號方式。F3（自動接續沒有花費上限）：同一次執行最多接續 `MAX_RESUMES = 3` 次（計數存在 checkpoint）、預算暫停時不接續，都標 failed（執行者採保守預設，使用者可改）；`AUTO_START_TASKS=false` 不影響接續，README 註明。F4：「重啟後重做」標記跨到下一次執行 → 執行開始與結束時清除。F5：重寫失敗會丟掉前一份 → 先寫暫存檔再置換。F6：換過引擎或 checkpointer 後接到舊 checkpoint → 比執行開始時間早的 checkpoint 不接續。QA 的 24 個攻擊測試中 23 個通過；剩下 1 個預設砍 8 次都要重新開工，與新上限相反。Docker 實測兩次（SWE 中途 `docker kill`）：斷線提示、重連、PM 不重跑、歷史一筆且只有 SWE 標「重啟後重做」。單元 2074（langgraph）／1794（legacy）、pg 145 全綠。

## M7 階段 3：匯入＋編制規劃

- [x] 32. 〔BE〕`TaskWatcher` 忽略第一層為 `source` 的路徑（`_process_file_if_watched`、`_existing_task_files`）；新測試檔（scan_now 與真實 Observer）。— done when: 通過；既有 watcher 測試綠。
  結果（2026-12-28）：watcher 監看的是專案資料夾，所以「第一層」以它為準；經 symlink 給的路徑也認得。`tests/test_task_watcher_source_dir.py` 4 測試；既有 watcher 測試未改、全綠。
- [x] 33. 〔BE〕GitHub 下載手動驗證＋網址解析：先 `curl -sI https://codeload.github.com/octocat/Hello-World/tar.gz/master`、`curl -sI https://github.com/octocat/Hello-World/archive/HEAD.tar.gz`、`curl -s https://api.github.com/repos/octocat/Hello-World | grep default_branch`，結果寫進「結果：」（與 plan §8 假設不同就停下來問）；`core/importer.py` 的 `parse_github_url`（≥15 正反例測試）。— done when: 通過。
  結果（2026-12-28）：codeload `tar.gz/master` 200（`application/x-gzip`）；`archive/HEAD.tar.gz` 302 → `codeload…/tar.gz/<sha>`；API `default_branch: master`，三者與 plan §8 相符。一個細節不同：以分支名下載時第一層資料夾是 `<repo>-<分支>`，不含 sha；改讀 tar 檔頭的 `comment`（git archive 寫入的 commit），需求不變。38 個正反例。
- [x] 34. 〔BE〕本機匯入（plan §8）：`resolve_local_source`、`copy_local_tree`、`config.get_import_root()`；compose 唯讀掛載 `${IMPORT_ROOT:-./imports}`、`.gitignore` 加 `imports/`。測試：`..`、絕對路徑、symlink 逃逸（目錄與檔案）、`.env`、`node_modules`、檔數／單檔／總量上限、失敗不留目錄。— done when: 通過。
  結果（2026-12-28）：`copy_local_tree` 與 35 共用 `_TreeWriter`（上限、`O_EXCL|O_NOFOLLOW`、出錯移除自己建的目錄）。排除名稱不分大小寫；指定的路徑本身也不能是被排除的資料夾。
- [x] 35. 〔BE〕GitHub tarball：`download_github_tarball`（transport 可注入、手動轉址白名單、30 MB／60 秒）、`extract_tarball`（只取 regular file、去第一層、記 sha、`..`／絕對路徑／連結／裝置檔略過）。測試以 `httpx.MockTransport` 與測試內產生的惡意 tar.gz；以 monkeypatch `socket` 證明不連網。— done when: 通過。
  結果（2026-12-28）：不用 `tarfile` 的解壓，逐檔讀寫；另加「解開後總量 500 MB」與單次讀取上限擋 gzip 炸彈；`trust_env=False`，不會帶出 `~/.netrc` 的帳密。32–35 共 155 測試（含既有 watcher）；另以真實的 octocat/Hello-World 手動跑過一次下載與解壓。單元 2174（langgraph）／1894（legacy）。
- [x] 36. 〔BE〕匯入工作：`imports` 表 migration（0002）、`ImportRepository`、`ImportService`（Semaphore、`.import-<uuid>`、rename、`ensure_project`、`import:progress`）、`api/imports.py`。測試（InMemory＋整合）：成功、衝突 409、`IMPORT_ROOT` 未設 409、失敗無殘留、匯入的 repo 含 pending 任務時佇列為空。— done when: 通過。
  結果（2026-12-28）：遷移編號是 0004（0002、0003 已被執行站用掉）；`staffing_proposals` 因此會是 0005。`core/import_service.py`：資料先放 `.import-<uuid>/` 再一次 rename；重啟後舊的匯入標 failed、只清自己的暫存目錄；啟動時不碰資料庫（第一次用到匯入功能才收尾舊的列）。DB 裡有同名舊紀錄時也回 409。檔案模式回 409。`import:progress` 另帶 `project_id`、`error`。依 0002、0003 的前例更新 `test_db_models.py`、`test_migrations.py` 的表格清單與版本號。單元 2209（langgraph）／1929（legacy）、pg 150 全綠。
- [x] 37. 〔BE〕掃描：`core/staffing_scan.py`（純函式、總量上限）與三種假 repo 的測試。— done when: 通過。
  結果（2026-12-28）：`core/staffing_scan.py`；最多 6 份文件、合計 24,000 字。
- [x] 38. 〔BE〕提案 schema 與 Mock 規則：`models/staffing.py`（`extra="forbid"`）、`validate_proposal`、`extract_json_block`、`mock_proposal`；測試（Mock 結果逐字、≥10 種不合格、JSON 擷取邊界）。— done when: 通過。
  結果（2026-12-28）：`models/staffing.py`；提案 2–6 席；`llm` 只接受人填的，模型寫的會被擋下；提案不能新增執行站，但可以沿用專案已有的。
- [x] 39. 〔BE〕編制規劃 graph（D19）：`staffing_proposals` 表（0003）、`ProposalRepository`、`core/staffing_graph.py`、`StaffingService`（Postgres checkpointer、thread_id；LLM 用 Task 25b 的 `project_llm_client()`）；學習註記（`Send`、map-reduce、重試迴圈、可編輯 interrupt、再次 interrupt）。測試：Mock 停在 review 且無寫入；scripted LLM 3 次壞 JSON → fallback；accept 寫入；不合格修改再停（§15 待驗證項）；reject；沒有文件跳過 summarize；injection 樣本不影響 provider；專案預設改為 Claude（假 SDK）時 propose 用該 model；整合測試：停在 review 時重建 service 仍可 accept。— done when: 通過；AC23 grep 加上 `staffing_graph.py`。
  結果（2026-12-28）：遷移編號是 0005。另分出 `core/staffing_ops.py`（graph 對外的動作）。§15 的「再次 interrupt」驗證可行：不合格的修改走回 review 會再停一次。等待審核的提案重啟後可繼續決定；還在評估中的重啟後標 failed。QA 關卡 F 後：新 agent 與座位在同一個交易寫入（座位先寫成 pending，重啟會接完）；中斷的接受沒有寫入時以最新的決定為準，已經生效時回 `decision_used: false`；提案可以沿用專案已有的 agent（只寫 id）。依前例更新 `test_checkpointing.py`（AC23 名單，本任務要求）、`test_db_models.py`、`test_migrations.py`。
- [x] 40. 〔BE〕staffing API 與事件（plan §7.2）；測試（start → awaiting_review → accept → applied；重複 decision 409；預算暫停 409；同專案第二個 start 409）。— done when: 通過。
  結果（2026-12-28）：比 plan 多一個 `GET /staffing`（回還沒決定的提案 id），畫面重新整理後才接得回來。單元 2284（langgraph）／1985（legacy）、pg 157 全綠。
- [x] F14. 〔FE〕匯入對話框（本機下拉＋子路徑、GitHub 網址＋分支、`lib/importRules.ts` 與後端同規則並測試、進度、完成後切換專案）。— done when: 測試通過；`FORCE_MOCK=true` 的 Docker 下完成一次本機匯入。
  結果（2026-12-28）：進度用輪詢 `GET /api/imports/{id}`（斷線、關掉面板都會等到結果；關掉後完成只跳通知，不強制切換專案）。實測時發現沒有任何專案的伺服器會永遠停在「連線中…」，改成「還沒有專案」加上怎麼做。獨立 Docker 環境（`FORCE_MOCK=true`）以瀏覽器完成本機匯入與 GitHub 匯入（octocat/Hello-World）。
- [x] F15. 〔FE〕提案審查（候選桌子半透明、理由與 fallback 標記、逐位編輯（含模型）、增刪、排序、422 錯誤留在畫面、接受後 `agent:joined`）。— done when: 測試通過；`FORCE_MOCK=true` 的 Docker 下完成「匯入 → 評估 → 修改 → 接受」。
  結果（2026-12-28）：`StaffingPanel.tsx`，進度用輪詢；重新整理、關掉面板後提案還在，未送出的修改不保留。Docker（`FORCE_MOCK=true`，獨立環境）以瀏覽器走完匯入 → 評估 → 422 → 修改 → 接受 → 新編制執行任務。同時修正匯入畫面獨立驗證的發現：手機轉向會清空面板、匯入中失去鍵盤焦點、失敗後專案 id 不再跟著來源。

> **QA 關卡 F**：通過（2026-12-28，第三輪）。已知限制：接受提案的交易剛寫入後資料庫就中斷，而且回復也寫不進去時，畫面會說套用失敗，但重啟後會換上該編制；資料庫中斷時 `GET /api/imports/{id}` 回 500。

## M8 階段 4：多條 pipeline（序列）

> **與執行站的接合（使用者 2026-12-04 確認）**：以下任務在原內容之外，加做 plan §10.2a 的對應項：41 加 E-d（每線驗證）；42 加 E-a 階段 4 的部分（每張任務依所屬線設定提示模式）與 E-f；43 加「關閉執行站檢查所有線」；45 加 E-a 階段 5 的部分（每線獨立實例含 RunAgent）；46 不變；47 加 AC-MP1（真 runner，兩線同時進執行站）；F16／F17 加 E-e 與 AC-MP3。新增 47b〔BE＋runner〕E-b 沙盒容量（預設 3、backend 端逾時大於 runner 排隊上限）與 AC-MP2 的測試。

先做（不依賴多條線，單線也受益）：
- [x] 40a. 〔BE〕每個執行座位自己的設定（plan §10.2a E-c、E-c1、E-c2）：Alembic 0003 `agents.execution`；`GET／PUT /agents/{id}/execution`（含 `null` 回到跟預設）；RunAgent 與徽章用「自己的 ?? 專案預設」；專案 `PUT /execution` 意義改為總開關＋預設值。— done when: 單元＋pg 整合測試（含 AC-MP5：沒設定的 run agent 行為不變）通過；執行站原有測試全綠。
- [x] 40b. 〔BE〕一條線多個 run 座位（E-c3）：SWE 的檔案清單說明含所有後續 run 座位的範本提示；QA 收到依序串起的報告；Mock 合併檔案清單；任一失敗退回最近的 make。— done when: 單元測試＋真 runner 整合測試（Go＋Java 同線，AC-MP4 的單線部分）通過；沒有 run 座位或只有一個時 prompt 逐字不變。
- [x] 40c. 〔FE〕「執行環境」面板的設定對象（E-c4）：專案預設／各執行 agent（跟預設或自訂、一鍵回預設）。— done when: 元件測試、`e2e:exec` 加一段「兩個執行 agent 不同映像檔」。

- [x] 41. 〔BE〕多條編制與選線：`validate_lineup` 放寬到 ≤3 條、恰一條 default；`route` 規則；`tasks.pipeline_id`；選線純函式與表格測試；envelope `pipeline_id`（**本任務可改 `core/ws_manager.py`**：`make_event`／`broadcast` 加有預設值的參數，None 時不加 key）。— done when: `test_ws_manager.py` 未改且綠；新測試通過。
- [x] 42. 〔BE〕orchestrator 依任務選線、graph 快取、`current_pipeline_id`、snapshot `pipelines[].stations`；測試兩條線交錯派發的事件與 envelope。— done when: 通過。
- [x] 43. 〔BE〕`POST`／`DELETE /pipelines`、任務建立的 `pipeline`；測試。— done when: 通過。
- [x] F16. 〔FE〕樓層（一條線一層、手機分頁切換、有動靜的分頁圓點）、同一 agent 多層分身、便條牆依線分段、3×8 桌版面（AC10 d）。— done when: 測試與 e2e 通過。

> **QA 關卡 G**。

## M9 階段 5：平行（每條線同時各一張；同一條線內一次一張）

- [x] 44. 〔BE〕`ProjectPipelines` 外觀物件：每條線一個 orchestrator（各自佇列與 worker）、`enqueue` 選線、`approve`／`reject` 找持有閘門的線、合併 snapshot（`pipeline` 仍為 default 線）。測試（InMemory）：既有介面行為不變。— done when: 通過；`test_api.py` 綠。
- [x] 45. 〔BE〕每線獨立 agent 實例、watcher／importer 的 callback 改走外觀物件、啟動恢復依 `pipeline_id` 分派、`_refresh_from_store` 在各線 worker 都生效。— done when: 測試通過。
  - 禁改例外（QA 關卡 H F2 補記，2026-12-15 使用者同意）：Task 44、45 修改了既有測試 `backend/tests/test_api_pipelines.py` 3 處期望值（202 → 200）並補斷言——每條線的編制調整只等**自己那條線**的任務，另一條線有任務在跑時不再延後；屬語意隨規格更新，當時應先停下來問而未記錄，此處補記。
- [x] 46. 〔BE〕`ProjectBudgetGuard`（sticky、只發一次 critical）；用量寫入以 `pg_advisory_xact_lock` 序列化。— done when: 兩線同時超標只一則 alert 的測試通過。
- [x] 47. 〔BE〕整合測試：兩線各一個閘門任務同時停住並分別 approve；兩線 50 個任務無狀態遺失；同一條線同時只有一張在跑；共用 `AsyncPostgresSaver` 的併發（§10.2 待驗證項）。— done when: 連跑 5 次通過。
  - 結果：`tests/integration/test_pipelines_parallel_pg.py`（2 個測試）與 `test_pipelines_parallel_real.py`（兩線同時跑 sandbox，歸 execution job）以 `CI=true` 各連跑 5 次全過；共用 `AsyncPostgresSaver` 的併發驗證無誤、結束後無殘留 thread。`ProjectPipelines._make` 加檢查：orchestrator 建錯線時拋 `ValueError`（單元測試覆蓋）。
- [x] 47b. 〔BE＋runner〕E-b 沙盒容量（plan §10.2a E-b；2026-12-04 須知已列、當時漏寫成任務，2026-12-15 補）：runner `RUNNER_MAX_WORKSPACES` 預設改 3（＝線數上限）；`RemoteRunner` 建立工作區的逾時大於 runner 排隊上限；AC-MP2 的測試。— done when: 三線同時進執行站都成功；容量 1 時第二個排隊後成功、不失敗（真 runner 整合測試）。
  - 結果：預設 2 → 3（`runner/app.py`、`runner/sandbox.py`、`compose.runner.yml`、`.env.example`、README）；`CREATE_TIMEOUT_S`（1200 s）本來就大於排隊上限（900 s），以測試釘住。新檔 `tests/integration/test_pipelines_capacity_real.py`（歸 execution job）：三線同時各跑一張、三個沙盒同時存在（peak 3，舊預設會是 2 而失敗）、全通過、無殘留；容量 1 時兩線都通過且同時最多一個沙盒（第二個排隊）。runner 自己的測試改為驗新預設（第 4 個排隊）。AC-MP2 已由 Task 42 的 `test_pipeline_lines.py` 覆蓋。runner 測試 65、capacity 測試 3 全綠。

> **2026-12-13 追加（使用者 2026-12-15 確認，不拆分；依規則選到的線不回寫 DB）**：plan §10.1／§10.2 只排了「一條線一層樓」的顯示，漏了管理線的畫面——後端 `POST`／`PUT`／`DELETE /pipelines` 與任務的 `pipeline` 欄位都有，前端卻只能改 `main`。以下 43b、F16b 補上，排在 F17 之前。

- [x] 43b. 〔BE〕補前端需要的欄位：(1) `pipeline:updated` 的 `pipeline` 帶 `route` 與 `is_default`（現在只有 `id／name／seats`，改 route 前端收不到）；(2) 任務的線：前端要看得出任務屬於哪條線。不改選線邏輯、不回寫依規則選到的線。— done when: 單元測試＋pg 整合測試；`test_api.py`、`test_ws_manager.py` 未改且綠。
  - 結果：(1) 只在專案有 2 條以上的線時加 `route`／`is_default`（單線時與以前逐字相同——`test_live_events.py` 以完全相等斷言單線的 payload，屬禁改檔；與 envelope `pipeline_id` 同一慣例）。`PipelineOrchestrator._pipeline_payload` 統一三處發送點；`ProjectPipelines` 經 `line_meta` 提供各線的規則與預設。(2) 不需改後端：`task.pipeline_id` 在明確指定時已存在（未指定時沒有這個 key），`GET /tasks/{id}` 的 `runs[].pipeline_id` 已是實際跑的線——原訂的 `ran_on` 取消，以測試釘住此契約。新檔 `tests/test_pipeline_line_meta.py`（4 個）；單元 1988（langgraph）／1737（legacy）、pg 整合 142 全綠。
- [x] F16b. 〔FE〕線的管理（依 43b）：
  - `net/api.ts`：`createPipeline`（POST，201 `{pipeline, effective}`）、`deletePipeline`（DELETE，200 `{pipeline_id, effective}`）；`PutPipelineRequest` 改成 `{seats?, name?, route?}` 至少一項；`NewTaskRequest.pipeline?`；`LIMITS.pipelines = 3`；`stubApi` 名單補上。
  - reducer：`pipeline:updated` 採用事件帶的 `route`／`is_default`（單線時事件不帶，沿用舊值）。
  - 新面板「生產線」（`Panel` 加 `lines`，工具列一個按鈕，沿用 `Sheet` 與 `ExecutionPanel` 的 200／202／409／422 處理）：列出各線（名稱、座位、規則、預設標記）；新增線（名稱、可選 id、從現有 agent 依序挑座位、規則：優先級多選＋標題正規式）；改名、改規則；刪除（`ConfirmDialog`，預設線不給刪，忙碌中顯示 409 原因，刪除後說明「排隊中的任務改走預設線」）；滿 3 條時新增按鈕停用並說明。本地驗證沿用 `validateSeats`，另加名稱必填、id 規則、正規式可編譯。
  - 派任務表單：有 2 條以上的線時多一個「生產線」下拉，預設「依規則自動選」（不送 `pipeline`）。任務詳情顯示所屬線（有 `pipeline_id` 就用它；沒有時顯示「依規則」＋最近一次 run 的 `runs[0].pipeline_id`）。
  - 座位編輯依樓層：`useLineup` 的動作都帶 `pipelineId`（拿掉寫死的 `MAIN_PIPELINE`，預設用 `defaultLineId()`）；Desk「×」把樓層 id 往上傳；新增 agent 表單有 2 條以上的線時可選要坐哪條線，「排在誰後面」依所選的線列出座位；Bench「回座」有多條線時先選線。滿席判斷依該線。
  - replay 模式：`fakeServer` 的 `fakeSetSeats`／`fakeCreateAgent`／`fakeDeleteAgent`／`pendingEvent` 改成依線，另加假的新增／刪除線（`pipeline:updated`、`pipeline:removed`）。
  - 測試：api、reducer、fakeServer、各元件（含 422 欄位錯誤、409、滿 3 條、預設線不可刪、單線時不出現選線下拉）；e2e（replay、離線）一段「新增快線 → 出現第二層 → 在快線移除一位 → 刪除快線 → 回到一層」。
  - — done when: typecheck、vitest、e2e 全綠；`FORCE_MOCK=true` 的 Docker 下在畫面上完成「新增快線（critical 規則）→ 派一張 critical、一張 medium → 兩層各一張同時跑 → 刪除快線」，全程不用 curl。
  - 結果：新面板 `components/panels/LinesPanel.tsx`（列表、新增、編輯、刪除；編輯也可改座位——板凳只列「哪條線都沒坐」的同事，要把主線的 QA 也排進快線只能在這裡）；`useLineup` 全部動作帶線（`seatsOf`／`defaultLine`，新增 `createPipeline`／`updatePipeline`（座位、名稱、規則一次送）／`deletePipeline`）；replay 改依線：某線的座位調整只等該線的任務（`selectLineTaskId`）。派任務表單有「依規則自動選」並預覽會走哪條線（`lib/lines.ts` 鏡像後端 `select_pipeline`）；任務詳情顯示「X（指定）」或「依規則（這次跑在「X」）」。typecheck 綠、vitest 54 檔 644 個全綠（新增 `lib/lines.test.ts`、`state/linesReducer.test.ts`、`LinesPanel.test.tsx`、`lineChoice.test.tsx`）、e2e 55 個全綠（新增 `tests/e2e/lines.spec.ts`；「panels stay inside the screen」加入生產線面板）。Docker（`FORCE_MOCK=true`）只用畫面：刪除忙碌中的快線 → 409 提示「任務 task-006 正在這條線上」；在桌上 approve 兩個閘門 → 刪除快線 → 新增快線（緊急規則）→ 派一張緊急（預覽「會走快線」）、一張中 → 兩層同時工作（進行中 2）→ 詳情「依規則（這次跑在「快線」）」→ 刪除快線，回到一層。

- [x] F17. 〔FE〕多張便條同時飛（每層一張）、reducer 依 envelope `pipeline_id` 分流的測試。— done when: 通過。
  - 結果：分流與每層的便條定位在 F16 已就緒（`lineOfEvent`、`deskKey`、`spotSelector` 以 `data-floor` 限定托盤）；本任務補：(1) 修正 `task:created` 會清掉**所有**樓層已完成的便條——平行時主線派新任務會把快線剛落進完成匣、還在歡呼的便條掃掉；改成只清同一層（單線／舊錄製檔行為不變）。(2) `backend/scripts/record_ws.py` 保留 envelope 的 `pipeline_id`（有才寫，舊錄製逐字不變；新測試 `tests/test_record_ws_lines.py`）。(3) 以真實後端（Docker、`FORCE_MOCK=true`）錄下兩線平行：`public/replay/recorded-parallel.jsonl`（快線 critical、主線 medium 交錯；每個任務事件都帶線）。(4) 測試 `state/parallelNotes.test.tsx`：錄製檔逐筆經 reducer——兩個 PM 同時工作各在自己樓層、同一個 SWE 兩張桌子各做不同任務（AC-MP3）、執行站紀錄只在主線任務、結束時各自落進自己樓層的完成匣；另一層的新任務不清本層完成便條（未修正時失敗）；兩張便條在同一次 render 各自從本層待辦匣飛到本層桌子。e2e `lines.spec.ts` 播 `recorded-parallel`：兩層便條同時在各自桌上、同一 SWE 兩層同時工作、都落地、console 乾淨；AC10 a 的無橫向捲軸清單加入此錄製檔。typecheck 綠、vitest 55 檔 657 個、e2e 57 個、後端單元 1989 全綠。

> **QA 關卡 H**。
>
> 結果（2026-12-15）：CONCERN → 已處理。F1（刪線與同線新任務同時發生：先刪 DB 再停線，中間有 await，任務開跑後停線失敗回 500、DB 與記憶體不一致）——改為先停線（忙碌檢查與移除之間無 await）再刪 DB，仍忙碌回 409；`PipelineOrchestrator.enqueue` 在事件迴圈本身呼叫時直接入列（跨執行緒才經 `call_soon_threadsafe`），刪線時一定找得到剛排進來的任務並轉走。回歸測試 `tests/test_line_removal_race.py`（DB 延遲 0／0.01／0.05 秒、enqueue 後立即刪線；修正前 3 個失敗）。F4（snapshot `live` 的 `<line>/<seat>` 鍵無測試，mutation B8 存活）——`tests/test_live_keys_lines.py`，B8 現在會被抓到。F2 補記於 Task 45 下的禁改例外。F3（commit 帶 `Co-Authored-By`）使用者決定維持現狀。修正後：單元 1994（langgraph）／1738（legacy）、pg 整合 142、真 runner 執行整合 24 全綠（第一次跑 `test_execution_restart_real.py` 的 `containers.list` 未用 `sparse=True`，碰到自行移除的沙盒而 NotFound——既有的測試競態，單獨與整套重跑皆過）。

## M10 階段 6：拆程序＋Redis（使用者定案保留、排最後；開始前 Lead 依當時程式碼展開任務）

- [ ] 48. 〔BE〕設計確認：snapshot 由 api 向 worker 請求或由 worker 寫入 Redis key（plan §10.3）——寫成短提案給 Lead／使用者選；`gate_decisions` 表（0004）。— done when: 決定寫回 plan。
- [ ] 49. 〔BE〕redis 服務（釘 digest、不對外、healthcheck）、`redis` 依賴、`RedisEventBus`、`tests/integration` 的 Redis 容器 fixture。— done when: 整合測試：publish → subscribe 轉 WS。
- [ ] 50. 〔BE〕`ControlBus`、`worker` 服務（同映像不同指令）、api 只留 REST／WS；approve 寫 `gate_decisions` 後 publish，worker 啟動與重連時補讀。— done when: 整合測試：worker 重啟期間送出的 approve 在其起來後生效。
- [ ] 51. 〔BE＋使用者〕Docker 實跑（`FORCE_MOCK=true`）：兩程序下錄的事件簽章與單程序（Task 26 的錄製）相同（`compare_ws_events.py`）；api 重啟期間 worker 繼續跑。— done when: 比對 exit 0。

> **QA 關卡 I**。

---

## 選配（不在 MVP；開始前先問）

- [ ] O1. 〔BE〕唯讀狀態檔（plan §17 O1）：DB 狀態節流後輸出成 `projects/<p>/tasks.status.yaml`，檔頭註明自動產生；測試：watcher 不會匯入它、tasks.yaml 不被修改。
- [x] O2. 〔BE＋FE〕取消待辦任務（plan §17 O2）：`DELETE /tasks/{tid}`（只限 pending）、佇列項目略過；便條卡片上的「取消」。
  - 結果：沒跑過的任務直接刪除；**重跑中的任務只取消這次重跑**，回到上次結果、歷史保留（計畫沒寫，刪掉會丟歷史）。`tasks.yaml`／`TODO.md` 來的任務記在 `projects.settings.cancelled_tasks`（id → 各筆內容雜湊，和刪除同一個交易），重啟或檔案變動都不會再匯入，直到該筆內容被改。worker 取件與取消用同一把鎖，不會取消到正要開始的任務；佇列中的舊項目實際移除；**取消過的 id 不再發給新任務**（QA：舊視窗會用同一個 id 取消到別張任務）。沒有執行紀錄的已完成任務重跑時先補一筆紀錄，取消重跑才回得去。新增一個事件 `task:cancelled`（只增不改），讓其他視窗同步。按鈕在便條卡片與任務詳情，檔案模式與回放不顯示。
- [ ] O4. 〔BE〕清除孤兒專案資料（plan §17 O4）：`scripts/prune_projects.py --dry-run／--yes`；測試。
