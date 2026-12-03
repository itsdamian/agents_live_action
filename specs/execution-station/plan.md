# Plan: 執行站（在沙盒裡真的跑程式）

Status: CONFIRMED（2026-11-26 使用者確認：Go＋Java 範本、Java 只保證 JDK＋JUnit 5 的 Maven 專案、runner 掛 Docker socket）

> 對應 `spec.md`（CONFIRMED 2026-11-26）。基底：`main` d73419f（live-action HUD MVP）。
> 現有程式的描述以 2026-11-26 讀到的程式碼為準：`models/lineup.py`（`KINDS = ("make", "check")`）、`core/pipeline_graph.py`（路由工廠 `make_seat_router`／`prev_maker`／`_rework_targets`、`make_custom_seat`、`with_phases`）、`core/pipeline.py`（`_run_station` 以 `asyncio.to_thread(agent.run, ...)` 執行、發 `station:update`）、`agents/base_agent.py`（`AgentResult`、`NO_EXECUTION_NOTE`）、`core/deliverables.py`（`extract_code_blocks` 只有語言、沒有路徑）、`db/models.py`（`AGENT_KINDS`、`STEP_KINDS` 為 CHECK constraint；`projects.settings` 為 JSONB）、`db/migrations/versions/0001_initial_schema.py`、`docker-compose.yml`、`compose.expose-backend.yml`。

## Approach

1. **`run` 是第三種座位**，和自訂 `make`／`check` 一樣是一個 custom seat，但它的 agent 是 `RunAgent`（不呼叫 LLM）。它照樣經過 `_run_station`，所以 `station:update`、log 檔、錯誤隔離、`with_phases` 全部沿用；路由上它的行為和 `check` 相同（失敗 → `rework` 退回最近的前方 make），只是「通過與否」來自結束碼，不是 `VERDICT` 行。
2. **SWE 改輸出「檔案清單」**：編制裡有 `run` 座位時，run 前方的 make（內建 SWE 與自訂 make）在 system prompt 收到格式說明，用 Markdown 區塊的資訊字串帶路徑（```` ```go path=core/domain/record.go ````），另可用一個 ```` ```run-commands ```` 區塊（JSON 陣列的 argv）建議指令。後端解析、做路徑安全檢查。
3. **工作區 = 專案副本 ＋ 檔案清單**：後端把 `projects/<p>/`（排除機密與產物）打成 tar，疊上 run 前方所有 make 的最新檔案清單（後面的覆蓋前面的），送給 runner。
4. **獨立的 runner 服務**（`runner/`，FastAPI＋Docker SDK）：只有它掛 Docker socket。API 以「工作區」為單位（建立 → 執行一或多個指令 → 刪除），沙盒容器參數全部由 runner 寫死，呼叫端只能選允許清單內的映像檔與 argv。後端以共用密鑰呼叫它。
5. **專案執行設定**存在 `projects.settings.execution`（JSONB，不用改表），在 HUD 上編輯；可選的 `projects/<p>/execution.yaml` 只在第一次掃描時匯入（比照 agents YAML 匯入）。變更的生效時機走既有的「重建 agent＋`request_lineup`」路徑（與 25b 的 LLM 變更相同）。
6. **執行紀錄**：`RunAgent` 結束時發新事件 `run:executed`（逐指令的 argv、結束碼、耗時、是否逾時／截斷／建議／略過）；`HistoryRecorder` 把它寫進新表 `task_run_executions`；完整輸出寫成交付檔 `NN_<seat>_report.md`；交給 QA 的是截斷到 16 KB 的報告。
7. **啟用方式**：比照 `compose.expose-backend.yml`，新增 `compose.runner.yml`（加 runner 服務、給 backend `RUNNER_MODE=remote` 與密鑰）。不加這個檔時 `RUNNER_MODE=off`，quickstart 完全不變。另有 `RUNNER_MODE=fake`（假 runner）給測試、replay 錄製與沒有 Docker 權限時的示範。

## Alternatives Considered

- **後端直接掛 Docker socket**（不另開服務）：最簡單，但後端同時持有 LLM 金鑰、處理外部輸入（LLM 輸出、匯入的 repo），等於讓整個後端擁有主機 root 權限。spec 已決定不採用。
- **runner 用 Docker-in-Docker（rootless）**，沙盒跑在 DinD 裡、逃逸也出不了 DinD：DinD 容器本身多半仍要 `privileged`，在 Docker Desktop（macOS）上不穩、映像檔快取與效能也差。第一版不採用；改成 runner 寫死安全參數＋只聽內部網路＋共用密鑰。日後要更強隔離時，runner 已預留 `RUNNER_RUNTIME`（例如 `runsc`，gVisor）傳給容器的 `runtime` 參數（spec Open Q1：第一版不測、不保證）。
- **docker-socket-proxy（限制可呼叫的 Docker API）**：只能限制「哪些端點」，限制不了 `containers/create` 的參數（例如 `Privileged`、掛載主機目錄），對我們最在意的風險沒有幫助，還多一層。不採用。
- **把執行做成 LLM agent 的 tool use**：那是下一份 spec；本功能只做固定指令，讓結果可重現、不花錢。
- **SWE 用結構化輸出（JSON）交檔案**：程式碼放在 JSON 字串裡要跳脫，LLM 出錯率高、人也難讀，Mock 也要另一條路徑。採用 Markdown 區塊加路徑（spec Open Q4）。
- **用 tmpfs 當 `/workspace`**：容器啟動前無法把檔案放進 tmpfs（`put_archive` 寫不進 tmpfs 掛載點），要改用 `exec tar -x` 從 stdin 解開，依賴映像檔裡有 `tar`。改用「匿名 volume＋啟動前 `put_archive`」，大小以上傳上限控制。實作時先做 spike 驗證（見 Risks）。
- **執行設定放在專案資料夾的檔案（唯一來源）**：可隨專案版本控制，但 HUD 不能改、DB 模式的其他設定（編制、LLM）都在 DB。採 DB 為事實來源、檔案只作初始值（spec Open Q5）。

## Architecture / Design Decisions

**E1 座位類型 `run`**
- `KINDS = ("make", "check", "run")`；`AGENT_KINDS` 同步（migration 0002 改 CHECK）。
- 合法性（`lineup_write_problem`／驗證函式）：`run` 前方至少一個 `make`；專案 `execution.enabled` 為 false 時不可加入 `run` 座位（422，繁中訊息）；`RUNNER_MODE=off` 時 409「執行環境未啟動」。
- `run` agent 沒有 prompt、`llm` 必須為 null；`AgentView.effective_llm` 為 `{"provider": "sandbox", "model": <映像檔短名>, "source": "execution", "mock_reason": null}`，前端以「沙盒」徽章顯示。
- 造型：`LOOKS` 新增 `"visor"`（run 座位預設）。
- 忙碌時改 `kind` 的 409 規則（Task 26a）照樣適用。

**E2 路由（`core/pipeline_graph.py`）**
- `make_seat_router`：`seat.kind in ("check", "run")` 且未通過 → `rework`。通過旗標：run 用 state 新 key `run_passed`（與 `check_passed` 分開，避免兩種座位相互覆蓋）。
- `seat_paths`、`_rework_targets`：`run` 與 `check` 同樣視為可退件座位，`prev_maker` 規則不變。
- `gate_seat_index`：`after_qa` 只看 `check`（不變，`run` 不算 check）；沒有 check 時仍為最後一個座位（可能是 run）。
- 新 node 工廠 `make_run_seat(seat, lineup)`（與 `make_custom_seat` 並列）：
  - 收集 run 前方所有 make 的最新輸出 → `parse_manifest` → 建工作區 → 呼叫 `orch._run_station`（`RunAgent` 在 thread 裡呼叫 runner）。
  - `result.success is False`（基礎設施錯誤）→ `{"error": ...}` → `fail`（不重做，spec R1 `error`）。
  - 失敗 → `run_passed=False`、`rework_target=prev_maker(...)`、`review_feedback=<報告摘要>`、`review_from=seat.id`、`rework_reason=f"{ID.upper()} still failing after {n} reworks"`。內建 SWE 從 `review_feedback` 讀退件意見的路徑已存在（自訂 make 也是）。
  - 輸出（報告）放進 `outputs[seat.id]`，下游的 QA／check 透過既有的 upstream 機制看到；內建 QA 另外在 context 加 `execution_report`（見 E6）。
- `with_phases`：run 座位的 step 1 `intake`（「收到 N 個檔案」）、step 2 改為逐指令的 `exec` 進度（`text`：「執行 `go test ./...`（3/4）」，可重複發）、step 3 `verdict`（passed／rework_target 與 check 相同）。`exec` 進度由 `RunAgent` 在 thread 中回呼，透過 thread-safe queue 交回 event loop 再 `writer(...)`（沿用 D16 token pump 的做法）。

**E3 檔案清單格式與解析（`core/execution/manifest.py`）**
- 檔案：```` ```<lang> path=<相對路徑> ````；沒有 `path=` 的區塊照舊當成一般程式碼（交付檔照舊寫出，但不進工作區）。
- 建議指令：```` ```run-commands ```` 內為 JSON 陣列，元素為字串陣列（argv）。
- 路徑規則：正規化後必須在工作區內；拒絕絕對路徑、`..`、反斜線開頭、`.git/` 底下、`.env*`、`agents/`、`deliverables/`、`logs/`；單檔 ≤ 512 KB、總量 ≤ 5 MB、最多 200 個檔案。被拒項目列在報告。
- 解析不到任何檔案 → run 結果 `failed`，退件意見說明格式（給 SWE 修正的機會，spec R2）。
- `run` 前方有多個 make 時依座位順序疊加，後者覆蓋前者；重做時用各 make 的最新輸出。

**E4 工作區（`core/execution/workspace.py`）**
- 從 `projects/<p>/` 走訪檔案：排除 `.git/`、`.env*`、`deliverables/`、`logs/`、`agents/`、`node_modules/`、`__pycache__/`、設定中的 `exclude` 樣式；不跟隨 symlink（略過）；專案副本上限 20 MB（超過 → `error`，原因可讀）。
- 疊上檔案清單後打成 tar（檔案擁有者設為 65534，權限 0644／目錄 0755），在記憶體中完成，不寫回專案資料夾（spec R3、AC7：測試比對執行前後的雜湊）。

**E5 專案執行設定（`core/execution/settings.py`）**
- `projects.settings.execution`：
  ```json
  {"enabled": false, "template": "go", "image": "golang:1.27-bookworm@sha256:...",
   "env": {"GOPROXY": "off", "GOTOOLCHAIN": "local", "GOFLAGS": "-mod=mod", "HOME": "/tmp", "GOCACHE": "/tmp/gocache"},
   "commands": [{"argv": ["gofmt", "-l", "."], "required": true, "timeout_s": 60, "fail_on_output": true},
                {"argv": ["go", "build", "./..."], "required": true, "timeout_s": 120}, ...],
   "total_timeout_s": 300, "exclude": [], "suggest_allow": ["go", "gofmt"], "max_suggested": 3}
  ```
  `fail_on_output`：結束碼 0 但有輸出也算失敗（`gofmt -l` 的慣例）。
- 範本（程式常數，`GET /api/execution/templates`）：
  - **Go**：官方 `golang` 映像檔（釘 digest）；`gofmt -l .`、`go build ./...`、`go vet ./...`、`go test ./...`；離線環境變數如上。
  - **Java**：本專案自建的 `ala-sandbox-java`（`runner/images/java/Dockerfile`：Eclipse Temurin JDK 21＋Maven，建置時先預熱本機 Maven repository：compiler、surefire、resources、jar 等標準 plugin 與 JUnit 5），因為 Maven 連編譯都要下載 plugin、沙盒又不能連網；指令 `mvn -o -q -B compile`、`mvn -o -q -B test`（`-o` 離線；不用專案的 `./mvnw`，它會下載 Maven 本身）。專案若用到預熱清單以外的相依，會以 Maven 的離線錯誤失敗，報告中說明原因。Gradle 不在第一版。
- 映像檔允許清單 = 範本用到的映像檔（`RUNNER_IMAGE_ALLOWLIST` 可在 runner 端擴充）；**runner 端再檢查一次**，後端檢查只為了給好的錯誤訊息。
- 驗證：argv 為 1–32 個非空字串、指令 ≤ 10 個、`timeout_s` ≤ 600、`total_timeout_s` ≤ 1200、`env` 的 key 不得是 `*_KEY`／`*_TOKEN`／`*_SECRET`（防止把金鑰放進沙盒）。
- 生效時機：`PUT /execution` 後 runtime 重建該專案的 `RunAgent` 實例並呼叫 `request_lineup`（閒置立即 200、否則任務結束後 202），與 25b 相同。
- `execution.yaml`（選用）：首次掃描專案時若存在就匯入為初始值，之後以 DB 為準（與 agents YAML 匯入相同的規則）。

**E6 prompt 的調整（spec Open Q6）**
- 編制中**沒有** `run` 座位：維持 Task 26c 的 `NO_EXECUTION_NOTE`。
- **有** `run` 座位：
  - run 前方的 make 不加 `NO_EXECUTION_NOTE`，改加 `FILE_MANIFEST_NOTE`（輸出格式、路徑規則、可建議指令、執行環境無網路）。
  - run 後方的 QA／check 改加 `EXECUTION_REPORT_NOTE`：「上游的執行報告是實際在沙盒中執行的結果，依它判斷能否編譯與通過測試；其餘依程式碼審查。」
- 都只加在真實 LLM 的 system prompt；Mock 的輸出規則見 E9。
- runtime 建 agent 時知道目前編制（`request_lineup` 時本來就重建 agent），所以 prompt 依編制決定。

**E7 runner 服務（`runner/`）**
- Python 3.11、FastAPI、`docker`（Docker SDK for Python）、uvicorn。不含任何 LLM 相關程式、不讀 `.env`。
- API（只在 compose 內部網路，不對主機開 port）：
  - `GET /health` → `{"status", "docker": bool, "images": [...]}`。
  - `POST /v1/workspaces`（multipart：`spec` JSON ＋ `files` tar）→ `{"id"}`。`spec` = `{image, env, ttl_s}`。
  - `POST /v1/workspaces/{id}/exec`（JSON `{argv, timeout_s, max_output_bytes}`）→ NDJSON 串流：`{"type":"started"}`…`{"type":"exited","exit_code","duration_ms","timed_out","truncated","output"}`。
  - `DELETE /v1/workspaces/{id}`。
  - 全部需要 `Authorization: Bearer <token>`，錯了回 401。
- **密鑰零設定**：runner 第一次啟動時產生隨機 token，寫入具名 volume `runner-secret` 的檔案；backend 以唯讀掛載同一個 volume 讀取。不需要使用者在 `.env` 設定。
- **沙盒容器參數（寫死，呼叫端不能改）**：`network_mode="none"`、`user="65534:65534"`、`read_only=True`、`tmpfs={"/tmp": "size=256m,exec"}`（`exec`：2026-12-03 實測 `go test` 會把測試執行檔放在 `/tmp` 再執行，預設的 noexec 會失敗；Maven 的 jansi 也要在 `/tmp` 載入原生函式庫。使用者已核准）、匿名 volume 掛在 `/workspace`，`working_dir="/workspace/src"`（volume 根目錄屬 root，檔案放在 65534 擁有的 `src/` 子目錄，見 Risks，Task 1 spike）、`cap_drop=["ALL"]`、`security_opt=["no-new-privileges"]`、`mem_limit="1g"`、`memswap_limit="1g"`、`nano_cpus=1e9`、`pids_limit=256`、`environment` 只有 spec 的 `env`、`labels={"ala.runner": "1"}`、`auto_remove=True`，容器指令為 `["sleep", str(ttl_s)]`（存活時間到了自己結束並被移除，處理後端重啟留下的孤兒，spec R10）。
- 檔案在容器啟動前用 `put_archive` 放進 `/workspace/src`；每個指令用 `exec_run`（argv、不經 shell）在 worker thread 執行；逾時 → kill 整個容器，該指令記為 `timed_out`，後續指令標「因逾時未執行」。
- 輸出上限：每指令保留開頭 64 KB＋結尾，總計 ≤ 1 MB，超過標 `truncated`。
- 同時工作區上限 `RUNNER_MAX_WORKSPACES`（預設 2），超過時排隊（`asyncio.Semaphore`）。
- 啟動時清除帶 `ala.runner=1` 標籤的殘留容器。
- 映像檔：允許清單內、本機沒有時由 runner 拉取（runner 本身可連網；沙盒不行）。`ala-sandbox-java` 由 `compose.runner.yml` 建置。
- 可選 `RUNNER_RUNTIME`（例如 `runsc`）傳給容器的 `runtime`，預設不設。

**E8 後端的 runner client（`core/execution/runner_client.py`）**
- `Runner` protocol：`create(spec, tar) -> id`、`exec(id, argv, timeout, on_event) -> ExecResult`、`delete(id)`。
- `RemoteRunner`（httpx 同步 client，在 `RunAgent` 的 thread 中使用；連線失敗、401、映像檔不允許、工作區建立失敗 → `RunnerUnavailable`／`RunnerRejected`）。
- `FakeRunner`：依設定的指令回傳固定結果（預設全部通過），`FAKE_RUNNER_FAIL_FIRST=true` 時每個任務第一次讓第一個必要指令失敗；尊重 `MOCK_STEP_DELAY_MS`（逐指令等待，spec R8）。
- `RUNNER_MODE=off|fake|remote`（程式預設 `off`）；`/api/health` 與 snapshot 新增 `runner: {"mode", "ok"}`。

**E9 `RunAgent`（`agents/run_agent.py`）與 Mock**
- 不繼承 LLM 的 `_call_llm` 路徑，但回傳相同的 `AgentResult`（`provider="sandbox"`、token 為 0，所以 `_record_usage` 自然略過）；新增可選欄位 `AgentResult.meta: dict | None = None`（既有呼叫端不受影響）放 `passed` 與逐指令結果。
- 流程：建立工作區 → 依序執行設定的指令 → 執行通過檢查的建議指令（不影響 passed）→ 一定 `delete`（`finally`）→ 組報告。整體逾時 `total_timeout_s`。
- per-task log 照 BaseAgent 慣例寫在 `logs/`（記錄指令與結果，不含工作區檔案內容）。
- **Mock SWE**（`MockLLMClient` 的 `swe`／`make` renderer）：只有 prompt 含 `FILE_MANIFEST_NOTE` 的標記時，才輸出該範本的最小可通過檔案清單（Go：`go.mod`、`hello.go`、`hello_test.go`；Java：`pom.xml`、`src/main/java/.../Hello.java`、`src/test/java/.../HelloTest.java`）。`MOCK_RUN_FAIL_FIRST=true` 時第一次輸出編譯不過的版本（真 runner 下示範退件）。預設編制的 Mock 輸出逐字不變（AC1）。

**E10 事件、歷史與資料（`core/task_history.py`、migration 0002）**
- 新事件 `run:executed`：`{task_id, station, attempt, passed, files: n, rejected_paths: [...], commands: [{argv, required, suggested, exit_code, duration_ms, timed_out, truncated, skipped_reason}]}`。不含輸出本文（輸出在交付檔），避免 WS 訊息過大。
- `agent:phase` 的 `phase` 新增值 `"exec"`（既有值不變）。
- `HistoryRecorder` 收到 `run:executed` 時寫 `task_run_executions`。
- `GET /tasks/{id}` 新增 `executions`（依 run 分組，含報告交付檔的路徑）；`GET /history` 不變（便條卡片只多一個「執行 ✓／✗」小標示，由 `path` 與新欄位 `run_passed` 推得）。

**E11 前端（`frontend/`）**
- `AgentKind` 加 `"run"`；`AddAgentForm` 可選「執行」（專案未啟用執行或 runner `off` 時停用並說明原因）；不顯示 prompt 與模型欄位。
- 桌子：`visor` 造型、「沙盒」徽章；`exec` phase 顯示逐指令進度；verdict 與 check 相同。
- `TaskDetail` 新分頁「執行報告」：每次執行的指令、結束碼、耗時、截斷標示，連到完整報告交付檔。
- 新面板「執行環境」（Header 選單）：啟用開關、範本、映像檔（下拉，只列允許清單）、指令清單編輯、上限（唯讀顯示）、runner 狀態。
- replay：用 `FakeRunner` 錄一份 `recorded-exec.jsonl`。

## Affected Files & Modules

**後端**
- `backend/models/lineup.py`：`KINDS`、`LOOKS`、驗證（run 前方要有 make、run 的 prompt／llm 規則）。
- `backend/db/models.py`、`backend/db/migrations/versions/0002_execution.py`（新）：`AGENT_KINDS` 加 `run`；新表 `task_run_executions`。`tests/test_migrations` 的 head 斷言改為 `0002`（預期的改動）。
- `backend/core/pipeline_graph.py`：路由（run 視同可退件座位）、`make_run_seat`、`with_phases` 的 `exec`、state 的 `run_passed`。
- `backend/core/pipeline.py`：`PipelineState` 欄位、`_run_station` 支援 progress 回呼（只給 RunAgent）。
- `backend/agents/run_agent.py`（新）、`backend/agents/base_agent.py`（`AgentResult.meta`；`FILE_MANIFEST_NOTE`、`EXECUTION_REPORT_NOTE` 與 `NO_EXECUTION_NOTE` 放一起）、`backend/agents/swe_agent.py`、`qa_agent.py`、`custom_agent.py`（依編制選 note）。
- `backend/core/execution/`（新）：`settings.py`、`templates.py`、`manifest.py`、`workspace.py`、`runner_client.py`、`report.py`。
- `backend/core/llm_client.py`：Mock 的檔案清單輸出。
- `backend/core/runtime.py`：建 `RunAgent`、依編制選 prompt note、執行設定變更 → 重建＋`request_lineup`、snapshot 與 health 的 `runner`。
- `backend/core/task_history.py`、`backend/core/stores/{memory,pg}.py`：`run:executed` → `task_run_executions`。
- `backend/api/execution.py`（新）：`GET`／`PUT /api/projects/{p}/execution`、`GET /api/execution/templates`；`backend/api/agents.py`（kind `run` 的驗證）、`backend/api/tasks.py`（`executions`）。
- `backend/config.py`：`RUNNER_MODE`、`RUNNER_URL`、`RUNNER_TOKEN_FILE`、`FAKE_RUNNER_FAIL_FIRST`、`MOCK_RUN_FAIL_FIRST`。
- `backend/core/project_scanner.py`／匯入：`execution.yaml` 初始值。

**runner（新）**
- `runner/app.py`、`runner/sandbox.py`、`runner/auth.py`、`runner/Dockerfile`、`runner/requirements.txt`、`runner/tests/`、`runner/images/java/Dockerfile`。

**部署與 CI**
- `compose.runner.yml`（新）、`docker-compose.yml`（backend 預設 `RUNNER_MODE=${RUNNER_MODE:-off}`）、`.env.example`、`README.md`（執行站一節）。
- `.github/workflows/ci.yml`：`runner` job（runner 單元測試＋需要 Docker 的沙盒整合測試，含拉 `golang` 映像檔）、changes 分流加 `runner/`；images job 加 runner 與 `ala-sandbox-java` 的建置。

**前端**
- `frontend/src/types/{events,api}.ts`、`AddAgentForm`、`Desk`、`TaskDetail`、新的 `ExecutionPanel`、`fakeServer`／replay fixture、e2e。

## Data Model / API Changes

- **DB（migration 0002）**
  - `agents.kind` CHECK：`make | check | run`。
  - 新表 `task_run_executions`：`id`、`run_id`（FK `task_runs.id` ON DELETE CASCADE）、`seq`（該 run 內第幾次執行站執行）、`station`、`passed`（bool）、`commands`（JSONB，逐指令結果，不含輸出）、`report_path`（text）、`at`。UNIQUE(`run_id`, `station`, `seq`)。
  - `projects.settings.execution`：JSONB 內的新 key，不改表。
- **REST**
  - `GET /api/projects/{p}/execution` → 設定＋`runner: {mode, ok}`；`PUT` → 200（閒置）／202（任務結束後）；422（驗證）；409（legacy／檔案模式、runner `off` 時啟用）。
  - `GET /api/execution/templates`。
  - `POST`／`PUT /agents`：`kind: "run"`（prompt 可省略、`llm` 必須為 null）。
  - `GET /tasks/{id}`：新增 `executions`。
  - `GET /api/health`、snapshot：新增 `runner`。
- **WebSocket**：新事件 `run:executed`；`agent:phase.phase` 新值 `exec`；`AgentView.effective_llm.provider` 新值 `sandbox`。既有事件與欄位不刪不改。
- **runner 內部 API**：見 E7（只在 compose 內部網路）。

## Risks & Mitigations

| 風險 | 緩解 |
|---|---|
| runner 掛 Docker socket＝持有主機 root 權限 | runner 不處理 LLM、不讀 `.env`、不對主機開 port、要密鑰；容器參數寫死、映像檔允許清單在 runner 端檢查；只在 `compose.runner.yml` 啟用；README 寫清楚風險；日後可換 gVisor（`RUNNER_RUNTIME`）。 |
| 沙盒逃逸或資源耗盡 | 無網路、非 root、唯讀根目錄、`cap_drop ALL`、`no-new-privileges`、記憶體／CPU／程序數上限、逾時殺容器、存活時間到自動移除；AC6 逐項有測試。 |
| 機密進沙盒 | 工作區排除 `.env*`、`.git/`；路徑規則擋 `.env`；`env` 的 key 檢查；runner 不帶任何環境變數進沙盒；AC6／AC7 測試。 |
| `put_archive` 與匿名 volume、`auto_remove` 的實際行為（含 Docker Desktop） | **Task 1 spike 已做（2026-11-30，macOS Docker Desktop／Server 29.8.0，`runner/spike/spike_docker.py`，21/21 通過）**：匿名 volume＋啟動前 `put_archive`、非 root 讀寫、`tmpfs /tmp`、唯讀根、無網路、`exec_run` 結束碼、kill 後容器與 volume 一併消失（`auto_remove`）、`sleep ttl` 到期自行消失、`cap_drop`／`no-new-privileges`／記憶體／pids 設定皆確認。**發現一項修正**：匿名 volume 的根目錄屬於 root，`put_archive` 無法改它（tar 的 `.` 項無效、唯讀根不能寫 `/`），非 root 因此不能寫 `/workspace`；改成 tar 內放 65534 擁有的 `src/` 子目錄、`working_dir=/workspace/src`（已驗證可寫檔、建目錄、覆蓋）。不需要改用 `exec tar -x`。Linux 尚未驗證：本機沒有 Linux，由 CI 的 runner job（Task 25）執行同一支 spike 腳本，結果補記於此。 |
| LLM 不照檔案清單格式輸出 | 格式說明簡短、附範例；解析不到檔案時以 `failed` 退件並附格式說明，讓 SWE 修正；記錄格式錯誤次數供觀察。 |
| 相依套件無法下載（沙盒無網路） | 第一版只支援標準函式庫、vendor 或映像檔內建的相依（spec 非目標）；Go 範本設 `GOPROXY=off`、`GOFLAGS=-mod=mod` 讓錯誤訊息清楚；Java 範本預熱標準 plugin 與 JUnit 5、以 `mvn -o` 執行；README 說明。 |
| Maven 預熱清單不夠（Spring Boot 等大量相依的專案跑不起來） | 第一版明確只保證「純 JDK＋JUnit 5」的 Maven 專案；預熱清單集中在 `runner/images/java/` 一處，之後可擴充或改成專案自帶映像檔。 |
| 執行時間拉長、HUD 卡住感 | `exec` phase 逐指令回報；runner 排隊時 phase 顯示「排隊中」；整體逾時上限。 |
| 映像檔第一次拉取很慢（golang 約 300 MB） | runner 啟動時預先拉允許清單內的映像檔（背景）；第一次執行顯示「準備映像檔」。 |
| 預設編制被影響 | 只有編制含 `run` 時才改 SWE／QA 的 prompt 與 Mock 輸出；AC1 以既有 golden 與事件序列測試鎖住。 |
| CI 時間與網路 | runner 整合測試獨立成 job、只在 `runner/`、`backend/core/execution/` 或 workflow 變更時跑；映像檔釘 digest。 |
| 後端重啟時執行中的工作區 | 任務依現行規則標 failed；容器 `sleep ttl`＋`auto_remove` 自行消失；runner 啟動時清標籤殘留。 |

## Non-Goals Reaffirmed

- agent tool use（SWE／QA 在沙盒裡自己寫檔、反覆執行）：下一份 spec；本功能的 runner API 以工作區＋多次執行設計，供它沿用。
- 修改真實的專案檔案或 git repo、commit、開 PR：沙盒內的修改跑完即丟。
- 沙盒連網、下載相依套件、兩段式（先下載再離線執行）。
- legacy 引擎與檔案模式。
- 多台機器、遠端 runner、Kubernetes、Windows 容器。
- Python、Node 等直譯式語言的範本；Gradle。
- 瀏覽器／網頁 QA：後續 spec（暫名 `browser-qa`），在沙盒內跑無頭 Chromium＋Playwright，另加一組映像檔與截圖輸出，runner API 不需重來。
- gVisor／Firecracker 等更強隔離（只預留 `RUNNER_RUNTIME`，不測試、不保證）。
- 覆蓋率、效能測試、安全掃描報告。
- 讓 LLM 自由決定任意指令：建議指令只能是允許清單內的執行檔，且不影響通過與否。
- 即時串流指令輸出到 HUD：只顯示逐指令進度與結果，完整輸出在事後的報告（spec Open Q7）。
