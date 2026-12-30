// Session lines in "生產線" (specs/claude-session-lines, Task 22): preselected where they can run, the
// reason where they can not, and only what changed is sent.

import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { SESSION_DEFAULTS, describeSession, seatLine, sessionForm, validateSessionForm } from "../../lib/sessionLine";
import { agent, ready } from "../../test/factories";
import { renderWith, stubApi } from "../../test/render";
import type { PipelineView, TaskSummary } from "../../types/events";
import { LinesPanel } from "./LinesPanel";

const MAIN: PipelineView = { id: "main", name: "主線", seats: ["pm", "swe", "qa"], pending_seats: null, is_default: true, route: null };
const AI: PipelineView = {
  id: "ai", name: "AI 線", seats: ["lead"], pending_seats: null, is_default: false, route: null, mode: "session", session: SESSION_DEFAULTS, running: null,
};
const sessions = (ok: boolean, reason: string | null = null) => vi.fn().mockResolvedValue({ sessions: { mode: ok ? "fake" : "off", ok, reason } });
const saved = () => ({ createPipeline: vi.fn().mockResolvedValue({}), putPipeline: vi.fn().mockResolvedValue({ effective: "now" }) });
const byMode = (name: RegExp) => screen.findByRole("radio", { name });

describe("a new line", () => {
  it("is a session line where sessions can run", async () => {
    const api = stubApi({ ...saved(), health: sessions(true) });
    renderWith(<LinesPanel />, ready({ pipelines: [MAIN] }), { api, projectId: "demo" });
    await userEvent.click(screen.getByRole("button", { name: "新增一條線" }));
    await vi.waitFor(async () => expect(await byMode(/Claude Code session/)).toBeChecked());
    expect(screen.queryByText(/^座位/)).toBeNull();
    await userEvent.type(screen.getByLabelText(/^名稱/), "AI 線");
    await userEvent.click(screen.getByLabelText("鼓勵分工"));
    await userEvent.clear(screen.getByLabelText(/^同時人數/));
    await userEvent.click(screen.getByRole("button", { name: "新增" }));
    expect(screen.getByLabelText(/^同時人數/)).toHaveAccessibleDescription("要填 1–8 的整數。");
    expect(api.createPipeline).not.toHaveBeenCalled();
    await userEvent.type(screen.getByLabelText(/^同時人數/), "2");
    await userEvent.click(screen.getByRole("button", { name: "新增" }));
    expect(api.createPipeline).toHaveBeenCalledWith("demo", {
      name: "AI 線", route: null, mode: "session", session: { ...SESSION_DEFAULTS, delegation: "encourage", max_concurrent: 2 } });
  });

  it("has seats where they can not, with the reason", async () => {
    renderWith(<LinesPanel />, ready({ pipelines: [MAIN] }), { api: stubApi({ health: sessions(false, "需要 TASK_STORE=db") }), projectId: "demo" });
    await userEvent.click(screen.getByRole("button", { name: "新增一條線" }));
    expect(await screen.findByText("現在不能用 Claude Code session：需要 TASK_STORE=db。")).toBeInTheDocument();
    expect(await byMode(/Claude Code session/)).toBeDisabled();
    expect(await byMode(/固定座位/)).toBeChecked();
  });

  it("says so when an agent has the id of the lead", async () => {
    const state = ready({ pipelines: [MAIN] });
    renderWith(<LinesPanel />, { ...state, agents: { ...state.agents, lead: agent("lead") } }, { api: stubApi({ health: sessions(true) }), projectId: "demo" });
    await userEvent.click(screen.getByRole("button", { name: "新增一條線" }));
    expect(screen.getByText(/已經有 id 是「lead」的同事/)).toBeInTheDocument();
  });
});

describe("an existing line", () => {
  it("shows its settings in words and sends only what changed", async () => {
    const api = stubApi({ ...saved(), health: sessions(true) });
    renderWith(<LinesPanel />, ready({ pipelines: [MAIN, AI] }), { api, projectId: "demo" });
    const item = document.querySelector('[data-line="ai"]') as HTMLElement;
    expect(within(item).getByText(describeSession(SESSION_DEFAULTS))).toBeInTheDocument();
    await userEvent.click(within(item).getByRole("button", { name: "編輯 AI 線" }));
    await userEvent.clear(screen.getByLabelText(/費用上限/));
    await userEvent.type(screen.getByLabelText(/費用上限/), "0.5");
    await userEvent.click(screen.getByRole("button", { name: "儲存" }));
    expect(api.putPipeline).toHaveBeenCalledWith("demo", "ai", { session: { ...SESSION_DEFAULTS, budget_usd: 0.5 } });
  });

  it("changes its mode with the seats, but not while a task is on it", async () => {
    const api = stubApi({ ...saved(), health: sessions(true) });
    const idle = ready({ pipelines: [MAIN, AI] });
    const { unmount } = renderWith(<LinesPanel />, idle, { api, projectId: "demo" });
    await userEvent.click(screen.getByRole("button", { name: "編輯 AI 線" }));
    await userEvent.click(await byMode(/固定座位/));
    await userEvent.click(screen.getByRole("button", { name: "加到最後" }));
    await userEvent.click(screen.getByRole("button", { name: "儲存" }));
    expect(api.putPipeline).toHaveBeenCalledWith("demo", "ai", { mode: "seats", seats: [expect.any(String)] });
    unmount();

    const task: TaskSummary = { id: "t1", title: "x", priority: "medium", status: "awaiting_approval", rework_count: 0 };
    renderWith(<LinesPanel />, { ...idle, tasks: { t1: task }, awaiting: { t1: { taskId: "t1", title: "x", pipelineId: "ai", station: "lead", approval: "after_qa" } } },
      { api, projectId: "demo" });
    await userEvent.click(screen.getByRole("button", { name: "編輯 AI 線" }));
    expect(await byMode(/固定座位/)).toBeDisabled();
    expect(screen.getByText(/「t1」還在這條線上/)).toBeInTheDocument();
  });
});

describe("the settings", () => {
  it("are checked as on the server", () => {
    const f = sessionForm();
    expect(validateSessionForm(f)).toEqual({});
    expect(validateSessionForm({ ...f, max_total: "0", budget_usd: "0.1", timeout_min: "120" })).toEqual({});
    expect(Object.keys(validateSessionForm({
      ...f, lead_name: "一二三四五六七八九十一二三四五", max_concurrent: "0", max_total: "1.5", budget_usd: "20.1", timeout_min: "x",
    })).sort()).toEqual(["budget_usd", "lead_name", "max_concurrent", "max_total", "timeout_min"]);
  });

  it("nobody is seated on a session line", () => {
    expect(seatLine([MAIN, AI], "ai", "main").line).toBe("main");
    expect(seatLine([AI], null, "ai")).toEqual({ lines: [], line: null });
  });
});
