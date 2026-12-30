# Agent Factory Platform

> A visual multi-agent dev pipeline: PM → SWE → QA agents pick up tasks dropped into `projects/`,
> orchestrated with **LangGraph** (`StateGraph`, `interrupt` / `Command` for human approval gates),
> backed by the **Claude API**, and streamed live to a factory-floor HUD over WebSocket.
> Built spec-first (spec → plan → tasks) with separate Developer and QA agent sessions — see [`specs/`](specs/).
> Docs are in Traditional Chinese.

將 AI agents 協作流水線視覺化的開發自動化平台。把專案放進 `projects/` 目錄，
系統會自動識別專案、初始化 agents，並在偵測到新任務時觸發流水線執行，透過工廠
流水線風格的即時 HUD 介面呈現每個 agent 的工作狀態。

任務依序流過三個站點：**PM_agent → SWE_agent → QA_agent**（QA 失敗會回送 SWE
重工，最多 3 次）。**DevOps_agent** 獨立於流水線之外，週期性監控系統健康。

## Quickstart（三步驟）

只要有 Docker，三個步驟就能跑起來：

```bash
# 1. 取得程式碼
git clone <this-repo-url>
cd agents_live_action

# 2. 建構並啟動服務（postgres、backend、frontend）
docker compose up --build

# 3. 開啟瀏覽器
open http://localhost:8080
```

前端在 `http://localhost:${FRONTEND_HOST_PORT:-8080}`（React 版 HUD，由非 root 的 Nginx 提供，容器內聽 8080，
只綁 `127.0.0.1`；用 `FRONTEND_HOST_PORT` 改埠）。
瀏覽器打開後選擇 `example-project`，就能看到內建的示範任務跑完整個 PM → SWE → QA
流水線。不需要 `.env`，沒有金鑰時就是 Mock 模式。

服務與埠：

| 服務 | 對外 | 說明 |
| --- | --- | --- |
| `frontend` | `127.0.0.1:8080`（`FRONTEND_HOST_PORT`） | Nginx（nginx-unprivileged，容器內 8080）：提供 React 版畫面，並把 `/api`、`/ws` 轉給 backend |
| `backend` | **不對外** | FastAPI；啟動時（`TASK_STORE=db`）先跑資料庫遷移。healthcheck 變 healthy 後前端才啟動 |
| `postgres` | `127.0.0.1:5433`（`POSTGRES_HOST_PORT`） | PostgreSQL 17，資料存在 volume `pgdata`；本機開發帳密 `factory`／`factory`／`factory`，可用 `POSTGRES_USER`／`POSTGRES_PASSWORD`／`POSTGRES_DB` 覆寫 |

`HUD_BIND_ADDR`（預設 `127.0.0.1`）決定埠綁在哪個位址；要讓區網其他機器連線才需要改。

**直接打 API**：backend 預設不對外。經前端即可：`curl http://localhost:8080/api/health`。
需要從主機直接連 backend 時，加上 override 檔（綁 `127.0.0.1:8001`，用 `BACKEND_HOST_PORT` 改埠）：

```bash
docker compose -f docker-compose.yml -f compose.expose-backend.yml up --build
curl http://localhost:8001/api/health
```

**不想產生任何真實 LLM 費用**（即使 `.env` 有金鑰）：`FORCE_MOCK=true docker compose up --build`，
再用 `curl http://localhost:8080/api/health` 確認回傳 `"force_mock": true`。

關閉服務：

```bash
docker compose down
```

## Mock 模式（免 API key）

**不需要任何 LLM API key 也能完整體驗。** 專案的預設模型就是 Mock；選了 Claude 但伺服器沒有
`ANTHROPIC_API_KEY`、或設了 `FORCE_MOCK=true` 時，也一律改用 Mock。流水線照常運作，agent 輸出會標示
`[MOCK MODE]`；所有 agent 都用 Mock 時，前端 header 也會顯示 `[MOCK MODE]`（原因是 `FORCE_MOCK` 或缺金鑰時一併註明）。這讓你可以在零設定的情況下直接看到範例任務跑完全程。

**Mock 節奏**：Mock 每站本來約 10 ms 就回答，畫面會像跳站。`MOCK_STEP_DELAY_MS` 讓每次 Mock 呼叫（內建三站、自訂 agent、
重做都算）回答前先等這麼多毫秒；`docker compose` 預設 `1500`（便條約每 1.5 秒移一站），直接跑後端時預設 `0`。
設 `MOCK_STEP_DELAY_MS=0` 關掉；不是非負整數時視為 `0` 並記一筆警告。等待不會卡住伺服器，真實 LLM 也不受影響。
**即時文字**（階段 2）：`LIVE_TOKENS=true` 時 agent 一邊產生回答一邊顯示在桌上（`agent:token`）；`docker compose` 預設開、直接跑後端時預設關。真實 LLM 費用不變（同一個請求，只是邊收邊讀）。
串流時（階段 2）Mock 的回答每 8 個字一塊，`MOCK_STREAM_CHUNK_DELAY_MS` 是兩塊之間的等待（`docker compose` 預設 `10`，畫面看得到逐段出字；直接跑後端時預設 `0`），規則同上。

要接上真實模型，複製環境變數範本、填入 `ANTHROPIC_API_KEY` 後重啟，再到畫面上選模型（見下一節）：

```bash
cp .env.example .env
# 編輯 .env，填入 ANTHROPIC_API_KEY
docker compose up
```

**目前只有 Anthropic（Claude）能真的呼叫。** `.env.example` 裡的 `OPENAI_API_KEY`、`GEMINI_API_KEY` 只是佔位：
OpenAI 的 client 還沒接上真正的 API（呼叫會直接失敗），Gemini 沒有 client（一律退回 Mock）。畫面的模型選單與
API 也只接受 Mock 與 Claude 模型。

金鑰只透過 `.env`（由 `docker compose` 帶入容器）或 host 環境變數注入，不會寫入映像檔。
本機不用 Docker 直接跑後端時不會讀取 `.env`，需自行 `export`（見下方「接上 Claude」）。

## 接上 Claude（Anthropic API）

流水線可以改用真實的 Claude 模型（非串流）。**真實呼叫會產生費用**，請先設定預算上限。

1. **設定金鑰與預算**（金鑰不要 commit，也不要貼進指令歷史）。後端與煙霧腳本**本身不會讀 `.env`**，
   `.env` 只有在 Docker 下才會生效，所以依你的執行方式擇一：

   - **Docker**：寫在 repo 根目錄的 `.env`，`docker compose` 的 `env_file` 會把它帶進容器：

     ```bash
     # repo 根目錄的 .env
     ANTHROPIC_API_KEY=你的金鑰
     PROJECT_BUDGET_USD=2      # 強烈建議：單一專案的花費上限（美元）
     ```

     預算上限也可以直接打在指令列，**指令列優先於 `.env`**：`PROJECT_BUDGET_USD=2 DAILY_BUDGET_USD=2 docker compose up`。
     優先順序是 shell → `.env` → 空（沒有上限）。後端啟動時會在日誌印出生效的上限
     （`Spend ceilings: daily $2, per project $2`）；如果填的值讀不懂（例如 `2usd`），日誌會警告「沒有套用上限」，
     而不是默默當成沒設。

   - **本機直接執行**（`uvicorn`、煙霧腳本）：`.env` **不會**被讀取，要先把變數放進目前的 shell。
     兩種方式擇一（路徑以 `backend/` 為目前目錄）：

     ```bash
     # 方式 A：互動輸入，金鑰不會出現在指令歷史
     read -rs ANTHROPIC_API_KEY && export ANTHROPIC_API_KEY
     export PROJECT_BUDGET_USD=2

     # 方式 B：把 repo 根目錄的 .env 載入目前的 shell（.env 須為 KEY=value 格式）
     set -a; source ../.env; set +a
     ```

     不要直接寫 `export ANTHROPIC_API_KEY=sk-...`：那會把金鑰留在 shell 歷史裡。

2. **在畫面上選模型**：header 的「模型」選單是專案預設（`PUT /api/projects/{id}/settings`），選 Claude
   模型前會先跳出確認（提醒會產生費用，並列出目前的預算上限）。可選 `claude-opus-5-6`、`claude-sonnet-5-6`、`claude-opus-5-5`、`claude-sonnet-5-5`、
   `claude-haiku-5-5`、`claude-fable-5-2`。流水線閒著時立刻生效，有任務在跑時從下一張開始。
   沒有金鑰時仍會改用 Mock，畫面會說明原因。

3. **想省錢就讓個別 agent 用較便宜的模型**：新增 agent 的表單可以選「模型」（預設跟著專案）；已存在的
   agent（含內建的 PM／SWE／QA）用 `PUT /api/projects/{id}/agents/{agent}` 帶
   `{"llm": {"provider": "anthropic", "model": "claude-haiku-5-5"}}`，`"llm": null` 表示跟著專案。
   模型 ID 不要帶日期後綴。

   以上需要資料庫模式（Docker 預設）。檔案模式（本機直接跑 `uvicorn`、沒設 `TASK_STORE=db`）下，
   模型仍讀各專案 `agents/*.yaml` 的 `llm_provider`／`llm_model`／`api_key_env`，畫面上的切換會被拒絕（409）。

**行為說明**

- **回答的語言**：任務的標題或說明有中文、日文或韓文時，會要求每一站用任務的語言回答（程式碼與 `Result: PASS`／`Result: FAIL` 維持英文）。
- **Opus 5.6 的資料保留**：Anthropic 要求帳號啟用 30 天資料保留才能使用；採零保留（ZDR）的組織請用 Opus 5.5。
- **拒絕後援（fallback）**：`claude-opus-5-6`、`claude-sonnet-5-6`、`claude-opus-5-5`、`claude-sonnet-5-5`、`claude-fable-5-2` 會自動開啟
  server-side fallback——模型的安全分類器拒絕時，API 會在同一次呼叫內改由後援模型回答。
  `claude-haiku-5-5` 與未知模型不使用此功能。
- **花費是估計值**：用量照 API 回報的 token 數、依內建單價（`core/usage_tracker.py`）計算。
  發生 fallback 時實際由別的模型計費，所以實際花費可能不同；以 Anthropic 帳單為準。
- **預算上限**：超過 `PROJECT_BUDGET_USD`／`DAILY_BUDGET_USD` 時會停止接收新任務並發出 critical 警示。
  每一次呼叫都會計入用量，包括重試的每一次，以及被拒絕（refusal）或被截斷（`max_tokens`）的那次。
- 輸出被截斷或被拒絕時，任務會標示為失敗（不會把殘缺的輸出傳給下一站），且不會自動重試。

**先用煙霧腳本確認連線**（只送一次很短的請求，由你手動執行）：

```bash
cd backend
python scripts/anthropic_smoke.py                       # 預設 claude-opus-5-5
python scripts/anthropic_smoke.py --model claude-haiku-5-5
```

會印出回覆的前 200 字、`stop_reason`、回應的模型、token 用量與估計花費；沒有金鑰時會說明如何設定並以狀態碼 2 結束。

## Claude Code session 線

一條生產線可以是一個 Claude Code session：團隊負責人（lead）看任務內容，自己決定要不要派 subagent、派幾位。
做完後由系統跑專案的測試，你看過差異、按「可以」之後，才會寫進專案。固定座位的線照舊，兩種可以並存。
設計文件：[`specs/claude-session-lines/`](specs/claude-session-lines/)。

### 用法

1. 「**生產線**」→「新增一條線」→ 「這條線怎麼工作」選 Claude Code session（能用時是預設；不能用時會寫原因）。
   可以設定模型、分工方式、人數、費用上限、時間上限與額外指示。
2. 派任務到這條線。每位 subagent 會有自己的桌子，做完就離開；上方是花費、上限與「中止」。
3. 輪到你時按「**看差異**」：逐檔看修改、測試結果與花費，再選「可以，寫入專案」、「重做」（可附意見、提高費用上限）或「放棄」。
   寫入後還能「復原」。檔案在這段時間被別人改過時，一個檔案都不會寫。
4. 「**專案筆記**」是每個 session 開始時都會讀到的事。lead 只能提議，要你存入才算數；在桌上直接按「可以」時，提議會留著等你決定。

任務詳情的「分工」分頁列出每個人的摘要與費用。

### 需要什麼

- `TASK_STORE=db`（Docker 預設）。
- 真的模型：`.env` 裡的 `ANTHROPIC_API_KEY`，並加上 `compose.runner.yml` 啟動（多了 `gateway` 與 `runner`）。
  金鑰只在 gateway；session 的容器拿到的是一次性通行碼，而且只連得到 gateway。
- 沒有金鑰也能看流程：`FORCE_MOCK=true` 時 session 是假的，畫面上的花費只是示範、不計入統計，只會提議新增一個 `mock-demo/<任務>.md`。
  任務標題放 `[solo]`、`[team]`、`[fix]`、`[cap]`、`[error]` 可以指定情境，沒放時用 `[team]`。
- 不需要後端也能看：`?replay=recorded-session`；重錄用 `python backend/scripts/record_session_replay.py --out frontend/public/replay/recorded-session.jsonl`。

### 費用與限制

- 每張任務預設最多 $2（可設 $0.1–$20），含重做；也受每日與專案預算限制。達到上限時已送出的請求會跑完，所以可能略為超出。
- 同時最多 8 人、一張任務最多 30 人、最長 120 分鐘。預設是 4 人、10 人、30 分鐘。
- `.env`、`.git/` 等受保護的檔案不會交給 session，也不會被寫回。session 連不到外部網路，不能安裝套件。
- 只有最近 20 張已寫入、20 張未寫入的任務保留逐行差異，更早的只剩檔案清單。
- 還原時若原位置被占用，舊檔會以 `.ala-old-…` 存在旁邊，「看差異」會列出檔名，直到你移走它。
- gateway 在請求途中被強制關閉時，那一次請求的費用不會被記到。

## 執行站（Execution station，選用）

預設**關閉**，上面的 Quickstart 完全不受影響。打開後，編制裡可以多一個「執行」座位（不呼叫 LLM）：它把前面
SWE 寫出的檔案放進**隔離的 Docker 沙盒**，真的跑建置與測試（Go：`gofmt`／`go build`／`go vet`／`go test`；
Java：`mvn compile`／`mvn test`；其他語言見下方表格），把真實輸出交給 QA 判斷；沒通過就退回 SWE 重做（上限同 QA，3 次）。
設計文件：[`specs/execution-station/`](specs/execution-station/)。

### 啟用

```bash
# 加上 compose.runner.yml：多一個 runner 服務，並建置各語言的沙盒映像檔 ala-sandbox-*（第一次要幾分鐘，共約 5 GB）
docker compose -f docker-compose.yml -f compose.runner.yml up --build
# 或在 .env 設 COMPOSE_FILE=docker-compose.yml:compose.runner.yml
```

然後在畫面上：

1. 按「**執行環境**」→ 選範本（語言）→ 打開「啟用執行站」→ 儲存。
2. 按「**新增 agent**」→ 工作方式選「**執行**」→ 座位排在 SWE 後面（前面至少要有一位「做事」的同事）。
3. 派任務。桌上會看到逐指令的進度；任務詳情的「執行報告」分頁列出每個指令的結果、耗時，並連到完整報告。

沒有 runner（`RUNNER_MODE=off`，預設）時，「執行」選項是停用的並說明原因，也無法啟用執行站。

**每個執行 agent 可以有自己的設定**（例如一位跑 Go、一位跑 Java）：「執行環境」上方的「設定對象」選專案預設或某個
執行 agent。專案預設＝總開關＋大家沿用的預設值；執行 agent 沒自訂時標「跟預設」，改了再儲存就變「自訂」，
按「回到跟專案預設」可以還原。一條線可以坐兩個執行 agent（例如 SWE → Go 執行 → Java 執行 → QA）：依座位順序各跑
各的，任何一個沒過就退回 SWE，QA 會收到每一站的報告。API 是 `GET／PUT /api/projects/{p}/agents/{id}/execution`
（body 為 `null` 時回到跟預設）。

**不會自動偵測專案語言**：範本、映像檔都由你選。沙盒裡放的是**專案資料夾的副本，再疊上 SWE 這次輸出的檔案**
（同路徑以 SWE 的為準），所以專案原有的程式碼、`go.mod`、`pom.xml` 都在；排除的有 `.env*`、`.git/`、`agents/`、
`deliverables/`、`logs/`、`node_modules/`、符號連結，整體上限 20 MB（可用「執行環境」的排除清單再排除）。副本只存在記憶體與沙盒裡，不會寫回專案資料夾。

### 風險：runner 掛了 Docker socket

runner 是整個專案裡**唯一**掛載 `/var/run/docker.sock` 的服務，能操作它的人就等於控制宿主機的 Docker。
所以它刻意做得很小：沒有 LLM 程式碼、不讀 `.env`、不對外開埠、只在自己的網路（只有 backend 一起加入）、每個
呼叫都要帶共用密鑰（首次啟動時隨機產生，放在 volume）。backend 重啟時，正停在執行站的任務會開一個新沙盒、從第一個指令重跑這一站（前面的站不重做），同一座位留下的舊沙盒會先刪掉；整組服務一起重啟時最多等 runner 60 秒。其他沒被刪除的沙盒會在存活時間（總逾時＋上述 TTL）到期後自己消失，不需要手動清理；runner 掛掉時，執行站以 `error` 結束、不退回 SWE。沙盒的參數寫死在 runner 裡，不能由專案或 agent 改：
無網路、非 root（uid 65534）、唯讀根目錄（只有工作區與 `/tmp` 可寫，`/tmp` 可執行但上限 256 MB）、丟掉所有
capabilities、`no-new-privileges`、記憶體 1 GB、程序數 256、工作區 20 MB；映像檔必須在允許清單內（字串完全相符）。
**只在自己的機器使用，不要把服務暴露在公開網路。** 這是對 live-action-hud 規格「匯入的程式碼不會被執行」的
例外：被執行的是 agent 產生的檔案，且只在上述沙盒裡。

### 沒有網路時的相依套件

沙盒不能下載任何東西，所以：

- **Go**：只能用標準函式庫（`go.mod` 要 go 1.21 以上，`GOPROXY=off`）。
- **Java**：只有 JDK 21、Maven 與預先放進映像檔的 `org.junit.jupiter:junit-jupiter:5.10.2`（test scope）；
  不要指定 plugin 版本，也不要加其他相依套件。要支援更多套件，在 `runner/images/java/warmup/pom.xml` 加進暖機清單、
  重建映像檔（改 tag）。
- **其他內建語言**：

  | 範本 | 環境 | 執行的指令 | 可用的套件 |
  | --- | --- | --- | --- |
  | Python | 3.13 | 語法檢查、`pytest` | 標準函式庫、pytest |
  | TypeScript | Node 24、TypeScript 7 | `tsc --noEmit`、`node --test` | Node 內建模組 |
  | JavaScript | Node 24 | `node --test` | Node 內建模組 |
  | Rust | 1.100 | `cargo fmt --check`（只提醒）、`cargo build`、`cargo test` | 標準函式庫 |
  | C++ | g++ 12、CMake 3.25 | `cmake`、`ctest` | 標準函式庫、GoogleTest |
  | PHP | 8.4 | 語法檢查、`phpunit` | PHPUnit 12（沒有 Composer） |
  | C# | .NET 10 | `dotnet build`、`dotnet test` | xUnit 2.9.3 |
  | Ruby | 3.4 | 執行 `test/` 的測試 | 標準函式庫、minitest |

  沒有任何測試時不算通過（Go 與 Rust 例外：工具本身把 0 個測試當成功）。要加套件就改 `runner/images/<語言>/`、換 tag，
  並同步 `backend/core/execution/languages.py`、`runner/app.py` 與 `compose.runner.yml`。
- **沒有內建的語言／自備映像檔**：自己建好映像檔，把它加進 `RUNNER_IMAGE_ALLOWLIST`（逗號分隔），重啟 runner，
  在「執行環境」選「自訂」並填指令。內建範本的映像檔已在允許清單。

### 假 runner 模式（不需要 Docker）

`RUNNER_MODE=fake` 用一個不會真的執行指令的假 runner，搭配 Mock LLM，拿來看畫面、錄 replay 和跑瀏覽器測試：

```bash
FORCE_MOCK=true RUNNER_MODE=fake FAKE_RUNNER_FAIL_FIRST=1 MOCK_RUN_FAIL_FIRST=1 MOCK_STEP_DELAY_MS=400 ...
```

- `FAKE_RUNNER_FAIL_FIRST`：假 runner 讓每張任務的第一次執行失敗一次；`MOCK_RUN_FAIL_FIRST`：Mock SWE 的第一份檔案清單是壞的，兩者一起就會看到一次退件重做。
- `MOCK_STEP_DELAY_MS` 對假 runner 是每個指令之間的等待（讓進度看得到）；對真 runner 沒有作用。
- `cd frontend && npm run e2e:exec`：起記憶體版的後端（`backend/scripts/serve_fake_exec.py`，以及 session 線用的 `serve_fake_session.py`）加 Vite，用瀏覽器走完整流程（需要 `EXEC_E2E_PYTHON` 指向裝好後端依賴的 Python）。
- replay：`?replay=recorded-exec`；重錄用 `python backend/scripts/record_exec_replay.py --out frontend/public/replay/recorded-exec.jsonl`。

### 環境變數

| 變數 | 預設 | 說明 |
| --- | --- | --- |
| `RUNNER_MODE` | `off` | `off`、`remote`（連 runner 服務；`compose.runner.yml` 已設好）、`fake` |
| `RUNNER_URL`、`RUNNER_TOKEN_FILE` | 由 compose 設定 | `remote` 時 backend 連線的位址與密鑰檔 |
| `RUNNER_IMAGE_ALLOWLIST` | 空 | 在內建映像檔之外額外允許的映像檔（逗號分隔） |
| `RUNNER_MAX_WORKSPACES` | `3` | runner 同時存在的沙盒數上限（＝一個專案最多 3 條線，三線同時進執行站不必排隊；滿了的請求排隊等候，最多 `RUNNER_QUEUE_TIMEOUT_S`） |
| `RUNNER_TTL_MARGIN_S` | `120` | backend 沒來得及刪除（當機、重啟）的沙盒，在總逾時之後再多活幾秒就自動消失；只有測試會調小 |
| `FAKE_RUNNER_FAIL_FIRST`、`MOCK_RUN_FAIL_FIRST`、`MOCK_STEP_DELAY_MS` | 關／關／0 | 見上，只用於示範與測試 |

## 專案結構

`./projects/` 以 volume mount 掛載進容器，主機與容器雙向同步。每個子資料夾即是一個
專案：

```
projects/
└── example-project/
    ├── tasks.yaml        # 任務定義（本專案已內建 3 個示範任務）
    ├── agents/           # agent 配置，首次掃描時自動建立
    └── logs/             # agent 執行日誌，自動生成
```

想新增自己的專案，只要在 `projects/` 底下建立一個資料夾並放入 `tasks.yaml` 即可，
系統會自動識別並補齊缺少的 `agents/` 預設配置。

**放進去的待辦任務會立刻開跑**（預設編制 PM → SWE → QA、專案預設模型，沒有金鑰時是 Mock）。想先設定好模型、編制、
執行環境再跑，設 `AUTO_START_TASKS=false`（`.env` 或 `AUTO_START_TASKS=false docker compose up`）：從 `tasks.yaml`
找到的待辦任務會留在待辦匣，到任務詳情按「開始這張任務」才排入佇列（只適用 `TASK_STORE=db`，也就是 Docker 預設；
在畫面上新增的任務一律立刻開始；重啟後仍未開始的任務會再次等待）。

**取消還沒開始的任務**：在待辦匣的便條卡片或任務詳情按「取消任務」。從沒跑過的會移除；等著重跑的只取消這次重跑，回到上次的結果。
`tasks.yaml` 裡的那一筆不會被改動，但也不會再匯入，除非你改了它的內容。已經開始的任務不能取消。API：`DELETE /api/projects/{p}/tasks/{tid}`（只適用 `TASK_STORE=db`）。

### 匯入現有程式碼

按畫面上的「匯入專案」，兩種來源：

- **本機資料夾**：把程式碼放進 `imports/`（不進版控），或用 `IMPORT_ROOT=/路徑 docker compose up` 指到別的資料夾。容器只能讀，不能改。
- **GitHub 公開 repo**：貼 `https://github.com/<擁有者>/<repo>`，可另填分支。不支援私有 repo。

匯入是複製一份到 `projects/<id>/source/`，之後原本的資料夾改了也不會跟著變。`.env*`、`.git`、`node_modules`、建置結果、
快取與所有 symlink 都不會匯入；上限 50 MB、5000 個檔案，超過 2 MB 的單一檔案會略過。匯入的內容裡即使有 `tasks.yaml`
或 `TODO.md` 也不會被執行。需要資料庫模式（Docker 預設就是）。

### 評估編制

按「評估編制」（匯入完成的通知上也有），系統會看專案的檔案、設定檔與文件，建議這條線需要哪些同事和理由。你可以改名字、
指示、模型、順序，增減座位，再按「接受」；接受之前什麼都不會變。專案已經有的 agent 會直接沿用；原本在線上但不在提案裡的同事會到板凳，不會被刪除。
等你決定的提案會存在資料庫，重新啟動後還在。`FORCE_MOCK=true` 時用固定規則產生提案，不呼叫模型；用真的模型時最多呼叫 9 次，
費用照常計入預算。

### tasks.yaml 格式

```yaml
tasks:
  - id: task-001
    title: "任務標題"
    description: "任務描述"
    priority: high        # critical | high | medium | low
    status: pending       # pending | in_progress | done | failed
    created_at: "2026-01-01T09:00:00"
    updated_at: "2026-01-01T09:00:00"
```

新出現的 `status: pending` 任務會自動送入流水線。也可以用 `TODO.md` 的 `- [ ]` 項目作為補充任務來源。

任務狀態存在哪裡，看 `TASK_STORE`：

- **資料庫模式**（`TASK_STORE=db`，`docker compose` 固定用這個）：PostgreSQL 是任務、歷史、花費、agent 編制的
  事實來源。`tasks.yaml`／`TODO.md` 只是新增任務的入口：新的 id 會匯入成 `pending`，檔案裡的 `status`
  一律忽略，狀態**不會**回寫到 `tasks.yaml`。

**多條線**（資料庫模式、LangGraph 引擎）：一個專案可以有 1～3 條線，其中一條是預設線。目前畫面還沒有對應操作，
要用 API：`POST /api/projects/{p}/pipelines` 新增（`{"name", "seats", "route"?}`），`PUT …/pipelines/{id}`
改座位、名稱或規則，`DELETE …/pipelines/{id}` 刪除（預設線、有任務在上面的線不能刪）。任務走哪條線：建任務時
指定 `pipeline` 就走那條；沒指定就由上往下找第一條規則符合的線，規則可以是 `title_regex`（標題比對，不分大小寫）
或 `priority_in`（優先序清單）；都不符合走預設線。整個專案目前仍一次只跑一張任務。agent 的 YAML 匯出／匯入
包含每一條線。
- **檔案模式**（`TASK_STORE=file`，本機直接跑 `uvicorn` 時的預設）：`tasks.yaml` 就是事實來源，狀態更新會回寫進去。

## Pipeline 引擎

PM → SWE → QA 的流程控制有兩種實作，用環境變數 `PIPELINE_ENGINE` 選擇：

- `langgraph`（預設）：以 LangGraph `StateGraph` 實作（`backend/core/pipeline_graph.py`），人工核准閘門使用 `interrupt()` + `Command(resume=...)`。
- `legacy`：原本的 `while` 迴圈（`backend/core/pipeline.py`），保留作為退路。

兩者對外行為相同（WebSocket 事件、任務狀態的寫入、交付檔）。要切回 legacy：

```bash
PIPELINE_ENGINE=legacy PIPELINE_CHECKPOINTER=memory docker compose up --build    # Docker
PIPELINE_ENGINE=legacy uvicorn main:app --port 8001  # 本地
```

legacy 引擎不能修改編制與模型（新增／移除 agent、切換模型會回 409），這些需要 `langgraph`＋`TASK_STORE=db`。

無效的值會在建立 pipeline 時直接報錯，訊息會列出合法值。`legacy` 不使用 checkpointer，所以 Docker 下
要一併設 `PIPELINE_CHECKPOINTER=memory`（`postgres` 只支援 `langgraph` 引擎；不支援的旗標組合會在啟動時報錯）。

## 本地開發（不用 Docker）

```bash
# 後端（埠用 8001，與前端 Vite dev server 預設的代理目標一致）
cd backend
uvicorn main:app --reload --port 8001
pytest -m "not integration"   # 單元測試，全部離線
pytest -m integration         # 需要 Docker（Testcontainers 啟動真的 Postgres）；沒有 Docker 時略過

# 前端 frontend/：見下一節
```

要用別的埠，啟動前端時用 `BACKEND_HOST_PORT=<埠>` 或 `VITE_BACKEND_URL=http://localhost:<埠>` 指過去。
直接跑 `uvicorn` 時預設是檔案模式（`TASK_STORE=file`），編制與模型不能在畫面上改（見上面「任務狀態存在哪裡」）。

### 前端 `frontend/`（React＋Vite＋TypeScript）

舊的原生 JavaScript 前端已在 F12 移除，`frontend/` 現在就是 React 版；`docker compose` 會 build 它
（多階段：Node build → nginx-unprivileged 提供 `dist/`）。需要 Node ≥ 24。

```bash
cd frontend
npm ci
npm run dev               # Vite dev server；/api、/ws 代理到 VITE_BACKEND_URL，預設 http://localhost:8001
npm run typecheck         # tsc -b --noEmit
npm run test              # Vitest（jsdom）
npm run build
npm run e2e               # Playwright 煙霧測試（AC10 a–f），見下
```

不需要後端也能看畫面：開 `http://localhost:5173/?replay=default-run`（另有 `custom-lineup`、`crowded`、
`crowded-3x8`、`gate`、`recorded-mvp`（Task 26 從真後端錄的）、`recorded-session`（Claude Code session 線）；`&speed=4` 加速；`?project=<id>` 指定專案）。

`npm run e2e` 會先 build，再用 `vite preview` 播放 replay，不連後端、不連網（Google Fonts 也攔下）。
不會自動下載瀏覽器：依序用 `PW_CHROMIUM_PATH`、`npx playwright install chromium` 裝的版本、Playwright
快取裡已有的 chrome-headless-shell。設 `E2E_BASE_URL=http://localhost:8080` 時不起 `vite preview`，改對已在跑的
build（例如 Docker 的 nginx）跑同一份測試。

`npm run e2e:live` 是另一份煙霧測試（`tests/live/`），經前端的 nginx 打真後端：派任務、閘門退件再核准（鍵盤）、
新增／移除 agent、切換模型的確認、任務詳情（日誌、交付檔下載）、機房、手機寬度、reduced motion。**只對
`FORCE_MOCK=true` 的後端跑**（測試開頭先查 `/api/health`，不是就停）。**前提是乾淨的專案**：測試會在專案裡
新增任務與 agent，對已經跑過、留有任務或自訂 agent 的資料庫重跑不保證通過，所以每次都用新的 compose 專案起、
結束時 `down -v` 把 volume 一起刪掉：

```bash
FORCE_MOCK=true FRONTEND_HOST_PORT=18080 POSTGRES_HOST_PORT=15433 docker compose -p hud-live up --build -d
LIVE_BASE_URL=http://localhost:18080 LIVE_COMPOSE_PROJECT=hud-live npm run e2e:live  # 後者讓斷線橫幅測試可停／啟 backend
docker compose -p hud-live down -v
```

給 QA 的人工檢查清單在 [`frontend/QA-CHECKLIST.md`](frontend/QA-CHECKLIST.md)。

## 技術棧

- **後端**：Python 3.11 / FastAPI / Pydantic v2 / watchdog / WebSocket；流程控制用 LangGraph（`StateGraph`、`interrupt`／`Command`）；真實模型用官方 `anthropic` SDK
- **前端**：`frontend/` 為 React＋Vite＋TypeScript；Docker 裡由 nginx-unprivileged（8080）提供 build 後的靜態檔，並反向代理 `/api`、`/ws`
- **部署**：Docker Compose（postgres、backend、frontend 三個 service）
- **測試**：全部離線、不呼叫真實 LLM。後端 pytest 約 1,960 個測試（含 integration，需要 Docker 的部分在沒有 Docker 時跳過）＋runner 服務自己的 97 個測試；
  前端 Vitest 547 個、Playwright 煙霧測試 51 個（`npm run e2e`，replay）＋12 個（`npm run e2e:live`，真後端）＋7 個（`npm run e2e:exec`，執行站、假 runner）

## 目前狀態與路線圖

已完成（`dev` 分支）：

- PM → SWE → QA 流水線、QA 退件重工、人工核准閘門、花費追蹤與預算上限、交付檔下載
- **LangGraph 引擎**（預設）：與原本的 `while` 迴圈引擎事件逐筆相同，可用 `PIPELINE_ENGINE` 切換對照
- **真實的 Claude API**（非串流）：重試分類、拒絕與截斷的處理、每一次呼叫（含失敗）都計入用量

**Agent 工廠現場**（`specs/live-action-hud/`）的 MVP 在 `feat/live-action-hud` 分支，等待驗收、尚未併入 `dev`：

- 每個 agent 是坐在桌前的小角色，便條紙在桌子之間傳遞；前端是 React＋Vite＋TypeScript，支援手機寬度
  - 畫面原型（假資料，可直接操作）：<https://claude.ai/artifact/Pyp7eHAp4MGq6MeviUsxcg>
  - 原型原始檔：[`specs/live-action-hud/prototype/agent-live-stage.html`](specs/live-action-hud/prototype/agent-live-stage.html)
- 動態編制：在畫面上新增、移除 agent，有任務在跑時等這張結束才套用
- 模型選擇：專案預設＋個別 agent 的 Claude 模型，`FORCE_MOCK` 與缺少金鑰時改用 Mock 並在畫面上說明
- PostgreSQL 是任務、歷史、花費、agent 編制的事實來源；核准閘門在重啟後可續跑；做到一半的任務從被打斷的那一站接著跑，前面的站不重跑、那一站重新計費，歷史標「重啟後重做」（LangGraph Postgres checkpointer）。同一次執行最多接續 3 次，預算暫停時不接續，兩者都標失敗、可手動重跑；`AUTO_START_TASKS=false` 只管待辦任務，做到一半的仍會接續

之後的階段（尚未開始）：LLM 輸出逐字串流、匯入專案並由 LLM 建議 agent 編制、多條 pipeline（序列與平行）、
拆成 api／worker 兩個程序＋Redis。

## 設計文件

採 spec-driven 流程（spec → plan → tasks），每份計畫在 `specs/<名稱>/`：

| 計畫 | 狀態 | 內容 |
| --- | --- | --- |
| [`specs/langgraph-pipeline/`](specs/langgraph-pipeline/) | 完成 | 把流程控制改寫成 LangGraph；含逐關卡的 QA 紀錄（`progress.md`） |
| [`specs/execution-station/`](specs/execution-station/) | 實作中（`feat/execution-station`） | 在隔離 Docker 沙盒跑建置與測試的執行站（runner 服務、Go／Java 範本） |
| [`specs/anthropic-provider/`](specs/anthropic-provider/spec.md) | 完成 | 接上 Claude API |
| [`specs/live-action-hud/`](specs/live-action-hud/) | MVP 待驗收（`feat/live-action-hud`）；後續階段未開始 | 工廠現場畫面（React）、PostgreSQL、動態編制、模型選擇；之後是串流、匯入、多條 pipeline |

## 開發方式

這是個人學習專案，主要目的是練習 LangGraph。設計與實作由作者主導、搭配
[Claude Code](https://claude.com/claude-code) 協作完成：每份計畫先寫 spec／plan／tasks，
再由 Developer 與 QA 兩個 agent 工作階段分關卡實作與覆核（定義在 `.claude/agents/`）。

CI（`.github/workflows/ci.yml`，GitHub Actions）依變更路徑跑：後端兩種引擎的單元測試＋integration、前端
typecheck／Vitest／build／離線 e2e、執行站的 `runner` job（真 Docker 沙盒）與假 runner 瀏覽器測試、Docker 映像檔建置與 `docker compose config`、gitleaks、actionlint；
全程 `FORCE_MOCK=true`，不使用任何 API 金鑰。

## 安全注意事項

- `.env` 內的 API key **不可以進版控**（已列在 `.gitignore`）。只有 `.env.example` 會被追蹤。
- 沒有使用者帳號與權限控管，設計上只在本機使用；不要把服務直接暴露在公開網路上。

## 授權

[MIT](LICENSE)
