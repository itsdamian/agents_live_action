import { act, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ApiRequestError } from "../../net/api";
import type { TaskDetailResponse } from "../../types/api";
import { agent, apply, ready, record, summary } from "../../test/factories";
import { renderWith, stubApi } from "../../test/render";
import { TaskDetail } from "./TaskDetail";

const seats = [
  { id: "pm", display_name: "PM", look: "glasses" as const, kind: "make" as const },
  { id: "designer", display_name: "設計師", look: "beret" as const, kind: "make" as const },
];

function detail(over: Partial<TaskDetailResponse> = {}): TaskDetailResponse {
  return {
    task: { ...record("task-004", "in_progress", 1), title: "加登入頁", description: "要有記住我", approval: "after_qa", priority: "high" },
    status_history: [{ agent: "PM_agent", status: "success", timestamp: "2026-11-17T09:00:03.5" }],
    logs: [{ name: "pm_001.log", agent: "PM_agent", timestamp: "2026-11-17T09:00:03", status: "success", execution_time: 2.4, size: 1536, content: "<script>alert(1)</script>\nline 2", content_url: "/api/projects/demo/tasks/task-004/logs/pm_001.log" }],
    deliverables: [{ name: "PM_agent_01.md", size: 2048, download_url: "/api/projects/demo/tasks/task-004/deliverables/PM_agent_01.md" }],
    usage: { input_tokens: 1200, output_tokens: 800, cost: 0.0123, call_count: 3 },
    runs: [
      {
        run_no: 2, pipeline_id: "main", outcome: "failed", reason: "QA still failing after 3 reworks", rework_count: 3, started_at: "2026-11-17T09:00:00", finished_at: "2026-11-17T09:04:00",
        cost_usd: 0.05, input_tokens: 100, output_tokens: 50, imported: false, seats,
        steps: [
          { seq: 1, kind: "station", station: "pm", status: "done", note: null, at: "2026-11-17T09:00:05" },
          { seq: 2, kind: "gate", station: "designer", status: "rejected", note: "再改一下", at: "2026-11-17T09:01:00" },
          { seq: 3, kind: "rework", station: "ghost", status: "rework", note: null, at: "2026-11-17T09:02:00" },
        ],
      },
      { run_no: 1, pipeline_id: null, outcome: null, reason: null, rework_count: 0, started_at: "2026-11-16T09:00:00", finished_at: null, cost_usd: 0, input_tokens: 0, output_tokens: 0, imported: true, seats, steps: [] },
    ],
    agent_outputs: [
      { station: "pm", display_name: "PM", content: "## 規格\n- 登入頁", truncated: false },
      { station: "designer", display_name: "設計師", content: "x".repeat(50), truncated: true },
    ],
    ...over,
  };
}

const live = (d: TaskDetailResponse = detail()) => {
  const api = stubApi({ taskDetail: vi.fn().mockResolvedValue(d) });
  return { api, mount: (state = apply(ready(), "station:update", { station: "pm", status: "working", task: summary("task-004") })) => renderWith(<TaskDetail taskId="task-004" />, state, { api, projectId: "demo" }) };
};
const tab = (name: string) => screen.getByRole("tab", { name });

describe("TaskDetail tabs", () => {
  it("loads the detail from the API for the project and task", async () => {
    const { api, mount } = live();
    mount();
    expect(await screen.findByRole("heading", { name: "加登入頁" })).toBeInTheDocument();
    expect(api.taskDetail).toHaveBeenCalledWith("demo", "task-004");
  });

  it("has the six tabs, the first selected", async () => {
    live().mount();
    await screen.findByRole("heading", { name: "加登入頁" });
    expect(screen.getAllByRole("tab").map((t) => t.textContent)).toEqual(["概況", "日誌", "交付檔", "執行報告", "各 agent 產出", "執行紀錄"]);
    expect(tab("概況")).toHaveAttribute("aria-selected", "true");
    expect(screen.getByRole("tabpanel")).toHaveAccessibleName("概況");
  });

  it("概況 shows status, priority, approval timing, reworks, usage and description", async () => {
    live().mount();
    await screen.findByRole("heading", { name: "加登入頁" });
    const panel = screen.getByRole("tabpanel");
    expect(within(panel).getByTestId("detail-status")).toHaveTextContent("進行中");
    expect(panel).toHaveTextContent("高");
    expect(panel).toHaveTextContent("全部通過後給我看");
    expect(panel).toHaveTextContent("1200 輸入 / 800 輸出 tokens，$0.01（3 次呼叫）");
    expect(panel).toHaveTextContent("要有記住我");
    expect(panel).toHaveTextContent("2026-11-17 09:00:03 PM_agent success");
  });

  it("日誌 shows each log as plain text (markup is not interpreted) with a link to the raw file", async () => {
    live().mount();
    await screen.findByRole("heading", { name: "加登入頁" });
    await userEvent.click(tab("日誌"));
    const panel = screen.getByRole("tabpanel");
    expect(panel.querySelector("script")).toBeNull();
    expect(panel).toHaveTextContent("<script>alert(1)</script>");
    expect(within(panel).getByRole("link", { name: "原始檔" })).toHaveAttribute("href", "/api/projects/demo/tasks/task-004/logs/pm_001.log");
    expect(panel).toHaveTextContent("1.5 KB");
  });

  it("狀態紀錄 shows the display name from the server, falling back to the log name when it is absent (Task 26a)", async () => {
    live(detail({
      status_history: [
        { agent: "security", status: "success", timestamp: "2026-11-17T09:01:00", display_name: "資安把關" },
        { agent: "PM_agent", status: "success", timestamp: "2026-11-17T09:00:03.5" },
      ],
    })).mount();
    await screen.findByRole("heading", { name: "加登入頁" });
    const items = screen.getByRole("tabpanel").querySelectorAll("ol li");
    expect(items[0]).toHaveTextContent("2026-11-17 09:01:00 資安把關 success");
    expect(items[0]).not.toHaveTextContent("security");
    expect(items[1]).toHaveTextContent("PM_agent success");
  });

  it("日誌 names each log's agent from the roster (built-in log names map to pm/swe/qa), else shows the name as is (Task 26a)", async () => {
    const log = detail().logs[0]!;
    const logs = [
      { ...log, name: "pm_001.log", agent: "PM_agent" },
      { ...log, name: "security_001.log", agent: "security" },
      { ...log, name: "ghost_001.log", agent: "ghost" },
    ];
    const state = ready({ agents: [agent("pm", { display_name: "產品經理" }), agent("swe"), agent("qa"), agent("security", { display_name: "資安把關", kind: "check" })] });
    live(detail({ logs })).mount(state);
    await screen.findByRole("heading", { name: "加登入頁" });
    await userEvent.click(tab("日誌"));
    const names = [...screen.getByRole("tabpanel").querySelectorAll("b")].map((b) => b.textContent);
    expect(names).toEqual(["產品經理", "資安把關", "ghost"]);
  });

  it("日誌 prefers the display_name the API gives each log (a deleted agent keeps its name), else the roster (Task 26a)", async () => {
    const log = detail().logs[0]!;
    const logs = [
      { ...log, name: "pm_001.log", agent: "PM_agent" },
      { ...log, name: "maker_001.log", agent: "maker", display_name: "打樣師" },
    ];
    const state = ready({ agents: [agent("pm", { display_name: "產品經理" }), agent("swe"), agent("qa")] });
    live(detail({ logs })).mount(state);
    await screen.findByRole("heading", { name: "加登入頁" });
    await userEvent.click(tab("日誌"));
    const names = [...screen.getByRole("tabpanel").querySelectorAll("b")].map((b) => b.textContent);
    expect(names).toEqual(["產品經理", "打樣師"]);
  });

  it("交付檔 lists downloads", async () => {
    live().mount();
    await screen.findByRole("heading", { name: "加登入頁" });
    await userEvent.click(tab("交付檔"));
    const link = screen.getByRole("link", { name: "PM_agent_01.md" });
    expect(link).toHaveAttribute("href", "/api/projects/demo/tasks/task-004/deliverables/PM_agent_01.md");
    expect(link).toHaveAttribute("download", "PM_agent_01.md");
  });

  it("各 agent 產出 shows each agent's text and says when it was cut off", async () => {
    live().mount();
    await screen.findByRole("heading", { name: "加登入頁" });
    await userEvent.click(tab("各 agent 產出"));
    const panel = screen.getByRole("tabpanel");
    expect(panel).toHaveTextContent("## 規格");
    expect(panel).toHaveTextContent("設計師");
    expect(panel.querySelectorAll("li")).toHaveLength(2);
    expect(within(panel).getAllByText("內容太長，只顯示前 20,000 字。")).toHaveLength(1);
  });

  it("執行紀錄 shows runs newest first with outcome, reason, seats and steps (names from the run's seat snapshot)", async () => {
    live().mount();
    await screen.findByRole("heading", { name: "加登入頁" });
    await userEvent.click(tab("執行紀錄"));
    const runs = document.querySelectorAll("[data-run]");
    expect([...runs].map((r) => r.getAttribute("data-run"))).toEqual(["2", "1"]);
    expect(runs[0]).toHaveTextContent("失敗");
    expect(runs[0]).toHaveTextContent("QA still failing after 3 reworks");
    expect(runs[0]).toHaveTextContent("座位：PM → 設計師");
    expect(runs[0]).toHaveTextContent("2. 閘門 設計師 rejected 再改一下");
    expect(runs[0]).toHaveTextContent("3. 重做 ghost"); // unknown station falls back to its id
    expect(runs[1]).toHaveTextContent("進行中");
    expect(runs[1]).toHaveTextContent("（匯入的歷史）");
  });

  it("empty tabs explain themselves", async () => {
    live(detail({ logs: [], deliverables: [], agent_outputs: [], runs: [] })).mount();
    await screen.findByRole("heading", { name: "加登入頁" });
    for (const [name, text] of [["日誌", "還沒有日誌。"], ["交付檔", "還沒有交付檔。"], ["各 agent 產出", "還沒有產出。"], ["執行紀錄", "沒有執行紀錄。"]]) {
      await userEvent.click(tab(name!));
      expect(screen.getByText(text!)).toBeInTheDocument();
    }
  });

  it("arrow keys move between tabs", async () => {
    live().mount();
    await screen.findByRole("heading", { name: "加登入頁" });
    tab("概況").focus();
    await userEvent.keyboard("{ArrowRight}");
    expect(tab("日誌")).toHaveFocus();
    expect(tab("日誌")).toHaveAttribute("aria-selected", "true");
    await userEvent.keyboard("{End}");
    expect(tab("執行紀錄")).toHaveFocus();
    await userEvent.keyboard("{ArrowRight}");
    expect(tab("概況")).toHaveFocus();
    await userEvent.keyboard("{ArrowLeft}");
    expect(tab("執行紀錄")).toHaveFocus();
  });
});

describe("TaskDetail: approval and refresh", () => {
  it("shows the approval controls when the task waits at a gate, and they call the API", async () => {
    const { api, mount } = live();
    (api.approve as ReturnType<typeof vi.fn>).mockResolvedValue({ task_id: "task-004", decision: "approved" });
    const s = apply(ready(), "task:awaiting_approval", { task: summary("task-004", "awaiting_approval"), station: "qa", approval: "after_qa" });
    mount(s);
    await screen.findByRole("heading", { name: "加登入頁" });
    expect(screen.getByTestId("detail-status")).toHaveTextContent("等你核准");
    await userEvent.click(within(screen.getByRole("tabpanel")).getByRole("button", { name: "可以" }));
    expect(api.approve).toHaveBeenCalledWith("demo", "task-004");
  });

  it("no approval controls without a gate", async () => {
    live().mount();
    await screen.findByRole("heading", { name: "加登入頁" });
    expect(screen.queryByRole("button", { name: "可以" })).toBeNull();
  });

  it("reloads when the task's status changes", async () => {
    const { api, mount } = live();
    const s = apply(ready(), "station:update", { station: "pm", status: "working", task: summary("task-004") });
    const { update } = mount(s);
    await screen.findByRole("heading", { name: "加登入頁" });
    expect(api.taskDetail).toHaveBeenCalledTimes(1);
    await act(async () => { update(apply(s, "task:completed", { task: summary("task-004", "done"), done_count: 1, deliverables: [] })); });
    expect(api.taskDetail).toHaveBeenCalledTimes(2);
    expect(await screen.findByText("完成")).toBeInTheDocument();
  });

  it("shows the server's error with a retry button", async () => {
    const taskDetail = vi.fn().mockRejectedValueOnce(new ApiRequestError(404, "Unknown task: task-004")).mockResolvedValue(detail());
    const api = stubApi({ taskDetail });
    renderWith(<TaskDetail taskId="task-004" />, ready(), { api, projectId: "demo" });
    expect(await screen.findByRole("alert")).toHaveTextContent("Unknown task: task-004");
    await userEvent.click(screen.getByRole("button", { name: "重試" }));
    expect(await screen.findByRole("heading", { name: "加登入頁" })).toBeInTheDocument();
  });
});

describe("TaskDetail (replay)", () => {
  it("builds a summary from the store and never calls the API", async () => {
    const api = stubApi();
    const s = apply(ready(), "station:update", { station: "pm", status: "working", task: summary("task-004") });
    renderWith(<TaskDetail taskId="task-004" />, s, { api, mode: "replay" });
    expect(await screen.findByRole("heading", { name: "加登入頁" })).toBeInTheDocument();
    expect(screen.getByText("回放模式沒有後端，這裡只顯示摘要。")).toBeInTheDocument();
    expect(screen.getByTestId("detail-status")).toHaveTextContent("進行中");
    expect(api.taskDetail).not.toHaveBeenCalled();
  });

  it("an unknown task says so", async () => {
    renderWith(<TaskDetail taskId="nope" />, ready(), { api: stubApi(), mode: "replay" });
    expect(await screen.findByText("找不到這張任務。")).toBeInTheDocument();
  });
});

describe("TaskDetail (replay): notes and execution passes", () => {
  const cmd = (argv: string[], ok = true) => ({
    argv, required: true, suggested: false, exit_code: ok ? 0 : 1, duration_ms: 500, timed_out: false, truncated: false, skipped_reason: null, ok,
  });
  const executed = (s: ReturnType<typeof ready>, attempt: number, passed: boolean) =>
    apply(s, "run:executed", {
      task_id: "task-004", station: "runner", attempt, passed, files: 3, rejected_paths: [],
      commands: [cmd(["go", "build", "./..."], passed), cmd(["go", "test", "./..."], passed)], report_path: null,
    });

  it("a note only the recorded note wall knows shows its summary instead of 'not found'", async () => {
    const history = { items: [{
      task_id: "task-009", title: "舊的任務", priority: "low", status: "done", pipeline_id: "main", outcome: "done", reason: null, rework_count: 2,
      path: ["pm"], cost_usd: null, started_at: null, finished_at: null, deliverable_count: 0, runs: 1, stale: false, seats: [],
    }], total: 1, counts: { pending: 0, in_progress: 0, awaiting_approval: 0, done: 1, failed: 0 } };
    renderWith(<TaskDetail taskId="task-009" />, ready(), { api: stubApi({ replayHistory: vi.fn().mockResolvedValue(history) }), mode: "replay" });
    expect(await screen.findByRole("heading", { name: "舊的任務" })).toBeInTheDocument();
    expect(screen.getByTestId("detail-status")).toHaveTextContent("完成");
    expect(screen.getByText("回放模式沒有後端，這裡只顯示摘要。")).toBeInTheDocument();
  });

  it("the passes of an execution seat seen in the replay show in 執行報告 (no report file in replay)", async () => {
    let s = apply(ready(), "station:update", { station: "pm", status: "working", task: summary("task-004") });
    s = executed(s, 1, false);
    s = executed(s, 2, true);
    renderWith(<TaskDetail taskId="task-004" />, s, { api: stubApi(), mode: "replay" });
    await screen.findByRole("heading", { name: "加登入頁" });
    await userEvent.click(screen.getByRole("tab", { name: "執行報告" }));
    const panel = screen.getByRole("tabpanel");
    expect(within(panel).getAllByRole("region", { name: /第 \d 次執行/ })).toHaveLength(2);
    expect(within(panel).getByRole("region", { name: /第 1 次執行/ })).toHaveTextContent("沒通過");
    expect(within(panel).getByRole("region", { name: /第 2 次執行/ })).toHaveTextContent("通過");
    expect(within(panel).getAllByText("沒有報告檔")).toHaveLength(2);
  });

  it("a task that never reached an execution seat still says so", async () => {
    const s = apply(ready(), "station:update", { station: "pm", status: "working", task: summary("task-004") });
    renderWith(<TaskDetail taskId="task-004" />, s, { api: stubApi(), mode: "replay" });
    await screen.findByRole("heading", { name: "加登入頁" });
    await userEvent.click(screen.getByRole("tab", { name: "執行報告" }));
    expect(screen.getByText("這張任務沒有經過執行站。")).toBeInTheDocument();
  });
});

describe("TaskDetail: start a held task (AUTO_START_TASKS=off)", () => {
  const pending = (over: Partial<TaskDetailResponse> = {}) =>
    detail({ task: { ...record("task-004", "pending"), title: "加登入頁" }, runs: [], ...over });
  const open = (d: TaskDetailResponse, extra: Record<string, unknown> = {}) => {
    const api = stubApi({ taskDetail: vi.fn().mockResolvedValue(d), ...extra });
    renderWith(<TaskDetail taskId="task-004" />, ready(), { api, projectId: "demo" });
    return api;
  };

  it("shows the explanation and the button when the server says the task is startable", async () => {
    open(pending({ startable: true }));
    const box = await screen.findByLabelText("尚未開始");
    expect(box).toHaveTextContent("AUTO_START_TASKS=false");
    expect(within(box).getByRole("button", { name: "開始這張任務" })).toBeEnabled();
  });

  it("pressing it calls POST start for the project and task, says so, and reloads the detail", async () => {
    const api = open(pending({ startable: true }), { start: vi.fn().mockResolvedValue({ task: {} }) });
    await userEvent.click(await screen.findByRole("button", { name: "開始這張任務" }));
    expect(api.start).toHaveBeenCalledWith("demo", "task-004");
    expect(await screen.findByText("已開始這張任務。")).toBeInTheDocument();
    expect(api.taskDetail).toHaveBeenCalledTimes(2);
  });

  it("a 409 is shown next to the button and the button stays", async () => {
    open(pending({ startable: true }), { start: vi.fn().mockRejectedValue(new ApiRequestError(409, "任務 task-004 不是等待開始的待辦（已排入佇列、執行中或已結束）")) });
    await userEvent.click(await screen.findByRole("button", { name: "開始這張任務" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("不是等待開始的待辦");
    expect(screen.getByRole("button", { name: "開始這張任務" })).toBeEnabled();
  });

  it("is not offered for a normal pending task, a running one, or older servers", async () => {
    open(pending({ startable: false }));
    await screen.findByRole("heading", { name: "加登入頁" });
    expect(screen.queryByLabelText("尚未開始")).toBeNull();
  });

  it("older servers (no `startable`) show nothing", async () => {
    open(pending());
    await screen.findByRole("heading", { name: "加登入頁" });
    expect(screen.queryByLabelText("尚未開始")).toBeNull();
  });

  it("not in replay (no server to start anything)", async () => {
    const api = stubApi();
    const s = apply(ready(), "task:created", { task: summary("task-004", "pending"), queue_size: 0 });
    renderWith(<TaskDetail taskId="task-004" />, s, { api, mode: "replay" });
    await screen.findByRole("heading", { name: "加登入頁" });
    expect(screen.queryByLabelText("尚未開始")).toBeNull();
  });
});

describe("TaskDetail 執行報告", () => {
  const cmd = (argv: string[], over: Record<string, unknown> = {}) => ({
    argv, required: true, suggested: false, exit_code: 0, duration_ms: 812, timed_out: false, truncated: false, skipped_reason: null, ok: true, ...over,
  });
  const runSeats = [...seats, { id: "runner", display_name: "Runner", look: "visor" as const, kind: "run" as const }];
  const withExecutions = () => {
    const d = detail();
    d.runs = [{
      ...d.runs[0]!, seats: runSeats,
      executions: [
        {
          station: "runner", seq: 1, passed: false, at: "2026-11-17T09:01:00", report_path: "03_runner_report.md",
          report_url: "/api/projects/demo/tasks/task-004/deliverables/03_runner_report.md",
          commands: [
            cmd(["gofmt", "-l", "."]),
            cmd(["go", "build", "./..."], { exit_code: 2, ok: false, duration_ms: 1530, truncated: true }),
            cmd(["go", "vet", "./..."], { exit_code: null, ok: false, skipped_reason: "前面的必要指令失敗" }),
            cmd(["go", "test", "./..."], { exit_code: null, ok: false, timed_out: true, duration_ms: 120000, required: false }),
            cmd(["make", "lint"], { suggested: true, skipped_reason: "不在允許清單" }),
          ],
        },
        {
          station: "runner", seq: 2, passed: true, at: "2026-11-17T09:03:00", report_path: null, report_url: null,
          commands: [cmd(["go", "test", "./..."], { duration_ms: 42, suggested: true })],
        },
      ],
    }, d.runs[1]!];
    return d;
  };

  it("lists every pass with its commands, results, durations and flags", async () => {
    live(withExecutions()).mount();
    await screen.findByRole("heading", { name: "加登入頁" });
    await userEvent.click(tab("執行報告"));
    const panel = screen.getByRole("tabpanel");
    const first = within(panel).getByRole("region", { name: "Runner 第 1 次執行" });
    expect(first).toHaveTextContent("沒通過");
    const rows = within(first).getAllByRole("row").slice(1).map((r) => [...r.querySelectorAll("td")].map((c) => c.textContent));
    expect(rows).toEqual([
      ["gofmt -l .", "通過", "0.8 秒", ""],
      ["go build ./...", "失敗（結束碼 2）", "1.5 秒", "輸出已截斷"],
      ["go vet ./...", "未執行（前面的必要指令失敗）", "—", ""],
      ["go test ./...", "逾時", "120.0 秒", "非必要"],
      ["make lint", "未執行（不在允許清單）", "—", "SWE 建議的"],
    ]);
    const second = within(panel).getByRole("region", { name: "Runner 第 2 次執行" });
    expect(second).toHaveTextContent("通過");
    expect(within(second).getByText("42 毫秒")).toBeInTheDocument();
    expect(within(second).getByText("SWE 建議的")).toBeInTheDocument();
  });

  it("links to the full report deliverable, or says there is none", async () => {
    live(withExecutions()).mount();
    await screen.findByRole("heading", { name: "加登入頁" });
    await userEvent.click(tab("執行報告"));
    const links = screen.getAllByRole("link", { name: "完整報告" });
    expect(links).toHaveLength(1);
    expect(links[0]).toHaveAttribute("href", "/api/projects/demo/tasks/task-004/deliverables/03_runner_report.md");
    expect(links[0]).toHaveAttribute("rel", "noopener noreferrer");
    expect(screen.getByText("沒有報告檔")).toBeInTheDocument();
  });

  it("says so when the task never reached an execution seat (also for older data without `executions`)", async () => {
    live().mount();
    await screen.findByRole("heading", { name: "加登入頁" });
    await userEvent.click(tab("執行報告"));
    expect(screen.getByText("這張任務沒有經過執行站。")).toBeInTheDocument();
  });

  it("shows the same passes after a reload (the data comes from the server, not from live events)", async () => {
    const { mount } = live(withExecutions());
    const first = mount();
    await screen.findByRole("heading", { name: "加登入頁" });
    first.unmount();
    live(withExecutions()).mount();
    await screen.findByRole("heading", { name: "加登入頁" });
    await userEvent.click(tab("執行報告"));
    expect(screen.getAllByRole("region", { name: /Runner 第 \d 次執行/ })).toHaveLength(2);
  });
});

describe("the task of a session line", () => {
  const lead = { id: "lead", display_name: "Lead", look: "beret" as const, kind: "make" as const };
  const session = detail({ runs: detail().runs.map((r) => ({ ...r, seats: [lead] })) });
  const person = (id: string, name: string, cost_usd: number, summary: string, commands: { turn: number; command: string }[] = []) =>
    ({ commands, id, name, role: id === "lead" ? "lead" : "general-purpose", model: null, status: "done", summary, input_tokens: 10, output_tokens: 5, cost_usd });

  it("分工 lists everyone with a summary and the cost", async () => {
    const changes = vi.fn().mockResolvedValue({ agents: [person("lead", "Lead", 0.3, "都合併了"), person("a", "寫後端", 0.2, "<b>後端</b>")] });
    renderWith(<TaskDetail taskId="task-004" />, ready(), { api: stubApi({ taskDetail: vi.fn().mockResolvedValue(session), changes }), projectId: "demo" });
    await userEvent.click(await screen.findByRole("tab", { name: "分工" }));
    const panel = screen.getByRole("tabpanel");
    expect(panel).toHaveTextContent("共 2 人，合計 $0.50");
    expect(panel).toHaveTextContent("<b>後端</b>");
    expect(panel).toHaveTextContent("帶隊");
  });

  it("分工 lists the commands each one ran, as text and by turn", async () => {
    const lead = person("lead", "Lead", 0.3, "", [{ turn: 1, command: "npm test" }, { turn: 2, command: "echo <b>x</b>" }]);
    const changes = vi.fn().mockResolvedValue({ agents: [lead, person("a", "寫後端", 0.2, "")] });
    renderWith(<TaskDetail taskId="task-004" />, ready(), { api: stubApi({ taskDetail: vi.fn().mockResolvedValue(session), changes }), projectId: "demo" });
    await userEvent.click(await screen.findByRole("tab", { name: "分工" }));
    await userEvent.click(screen.getByText("執行過的指令（2）")); // and none for who ran nothing
    const items = within(screen.getByRole("list", { name: "Lead執行過的指令" })).getAllByRole("listitem");
    expect(items.map((li) => li.textContent)).toEqual(["第 1 輪npm test", "第 2 輪echo <b>x</b>"]);
  });

  it("still opens when the session can not be read", async () => {
    renderWith(<TaskDetail taskId="task-004" />, ready(), { api: stubApi({ taskDetail: vi.fn().mockResolvedValue(session), changes: vi.fn().mockRejectedValue(new ApiRequestError(404, "x")) }), projectId: "demo" });
    await userEvent.click(await screen.findByRole("tab", { name: "分工" }));
    expect(screen.getByText("還沒有分工紀錄。")).toBeInTheDocument();
  });
});
