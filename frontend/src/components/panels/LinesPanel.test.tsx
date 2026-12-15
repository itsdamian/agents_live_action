// "生產線" (F16b): list, add, edit, delete lines over REST; the server's 422 / 409 stay on screen.

import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ApiRequestError } from "../../net/api";
import { agent, ready } from "../../test/factories";
import { fakeReplay, renderWith, stubApi } from "../../test/render";
import type { PipelineView } from "../../types/events";
import { LinesPanel } from "./LinesPanel";

const MAIN: PipelineView = { id: "main", name: "主線", seats: ["pm", "swe", "qa"], pending_seats: null, is_default: true, route: null };
const FAST: PipelineView = { id: "fast", name: "快線", seats: ["pm", "swe"], pending_seats: null, is_default: false, route: { priority_in: ["critical"] } };
const DOCS: PipelineView = { id: "docs", name: "文件線", seats: ["swe"], pending_seats: null, is_default: false, route: null };

const mount = (pipelines: PipelineView[], api = stubApi()) => {
  renderWith(<LinesPanel />, ready({ pipelines }), { api, projectId: "demo" });
  return api;
};
const item = (id: string) => document.querySelector(`[data-line="${id}"]`) as HTMLElement;

describe("LinesPanel: the list", () => {
  it("shows each line's seats and rule; the default line is marked and has no delete", () => {
    mount([MAIN, FAST, DOCS]);
    expect(within(item("main")).getByText("預設")).toBeInTheDocument();
    expect(within(item("main")).getByText("PM → SWE → QA")).toBeInTheDocument();
    expect(within(item("main")).queryByRole("button", { name: "刪除 主線" })).toBeNull();
    expect(within(item("fast")).getByText("收：優先序是 緊急的任務。")).toBeInTheDocument();
    expect(within(item("docs")).getByText("沒有規則：只收指定這條線的任務。")).toBeInTheDocument();
  });

  it("with three lines the add button is off and says why", () => {
    mount([MAIN, FAST, DOCS]);
    expect(screen.getByRole("button", { name: "新增一條線" })).toBeDisabled();
    expect(screen.getByText(/最多 3 條線/)).toBeInTheDocument();
  });
});

describe("LinesPanel: adding a line", () => {
  it("sends name, id, seats in order and the rule", async () => {
    const api = mount([MAIN], stubApi({ createPipeline: vi.fn().mockResolvedValue({ pipeline: FAST, effective: "now" }) }));
    await userEvent.click(screen.getByRole("button", { name: "新增一條線" }));
    await userEvent.type(screen.getByLabelText(/^名稱/), "快線");
    await userEvent.type(screen.getByLabelText(/^id/), "fast");
    const pick = screen.getByLabelText("要加入的同事");
    await userEvent.selectOptions(pick, "SWE");
    await userEvent.click(screen.getByRole("button", { name: "加到最後" }));
    await userEvent.selectOptions(screen.getByLabelText("要加入的同事"), "PM");
    await userEvent.click(screen.getByRole("button", { name: "加到最後" }));
    await userEvent.click(screen.getByRole("button", { name: "PM 往前" }));
    await userEvent.click(screen.getByRole("checkbox", { name: "緊急" }));
    await userEvent.click(screen.getByRole("button", { name: "新增" }));
    expect(api.createPipeline).toHaveBeenCalledWith("demo", { id: "fast", name: "快線", seats: ["pm", "swe"], route: { priority_in: ["critical"] } });
    // Back to the list once added.
    expect(await screen.findByRole("button", { name: "新增一條線" })).toBeInTheDocument();
  });

  it("checks the form first: a name, at least one seat", async () => {
    const api = mount([MAIN]);
    await userEvent.click(screen.getByRole("button", { name: "新增一條線" }));
    await userEvent.click(screen.getByRole("button", { name: "新增" }));
    expect(screen.getByText("線的名稱要填。")).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText(/^名稱/), "快線");
    await userEvent.click(screen.getByRole("button", { name: "新增" }));
    expect(screen.getByText("至少要有一個座位。")).toBeInTheDocument();
    expect(api.createPipeline).not.toHaveBeenCalled();
  });

  it("keeps the server's 422 on screen with each error", async () => {
    const err = new ApiRequestError(422, "新增線的內容不合格", [{ field: "route.title_regex", message: "title_regex 不是合格的正規表示式" }]);
    mount([MAIN], stubApi({ createPipeline: vi.fn().mockRejectedValue(err) }));
    await userEvent.click(screen.getByRole("button", { name: "新增一條線" }));
    await userEvent.type(screen.getByLabelText(/^名稱/), "快線");
    await userEvent.click(screen.getByRole("button", { name: "加到最後" }));
    await userEvent.click(screen.getByRole("button", { name: "新增" }));
    expect(await screen.findByText("新增線的內容不合格")).toBeInTheDocument();
    expect(screen.getByText("title_regex 不是合格的正規表示式")).toBeInTheDocument();
    expect(screen.getByRole("form", { name: "新增一條線" })).toBeInTheDocument();
  });
});

describe("LinesPanel: editing a line", () => {
  it("sends only what changed", async () => {
    const api = mount([MAIN, FAST], stubApi({ putPipeline: vi.fn().mockResolvedValue({ pipeline: FAST, effective: "now" }) }));
    await userEvent.click(screen.getByRole("button", { name: "編輯 快線" }));
    await userEvent.clear(screen.getByLabelText(/^名稱/));
    await userEvent.type(screen.getByLabelText(/^名稱/), "急件線");
    await userEvent.click(screen.getByRole("button", { name: "儲存" }));
    expect(api.putPipeline).toHaveBeenCalledWith("demo", "fast", { name: "急件線" });
  });

  it("changes seats and the rule together; clearing the rule sends null", async () => {
    const api = mount([MAIN, FAST], stubApi({ putPipeline: vi.fn().mockResolvedValue({ pipeline: FAST, effective: "next_task" }) }));
    await userEvent.click(screen.getByRole("button", { name: "編輯 快線" }));
    await userEvent.click(screen.getByRole("button", { name: "加到最後" })); // QA, the only one free
    await userEvent.click(screen.getByRole("checkbox", { name: "緊急" }));
    await userEvent.click(screen.getByRole("button", { name: "儲存" }));
    expect(api.putPipeline).toHaveBeenCalledWith("demo", "fast", { seats: ["pm", "swe", "qa"], route: null });
  });

  it("the default line has no rule to edit", async () => {
    mount([MAIN, FAST]);
    await userEvent.click(screen.getByRole("button", { name: "編輯 主線" }));
    expect(screen.queryByRole("checkbox", { name: "緊急" })).toBeNull();
  });

  it("an unchanged form sends nothing", async () => {
    const api = mount([MAIN, FAST]);
    await userEvent.click(screen.getByRole("button", { name: "編輯 快線" }));
    await userEvent.click(screen.getByRole("button", { name: "儲存" }));
    expect(api.putPipeline).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "新增一條線" })).toBeInTheDocument();
  });
});

describe("LinesPanel: deleting a line", () => {
  it("asks first, then deletes", async () => {
    const api = mount([MAIN, FAST], stubApi({ deletePipeline: vi.fn().mockResolvedValue({ pipeline_id: "fast", effective: "now" }) }));
    await userEvent.click(screen.getByRole("button", { name: "刪除 快線" }));
    const dialog = screen.getByRole("alertdialog", { name: "刪除「快線」？" });
    expect(dialog).toHaveTextContent("改走「主線」");
    await userEvent.click(within(dialog).getByRole("button", { name: "刪除" }));
    expect(api.deletePipeline).toHaveBeenCalledWith("demo", "fast");
  });

  it("cancel deletes nothing", async () => {
    const api = mount([MAIN, FAST]);
    await userEvent.click(screen.getByRole("button", { name: "刪除 快線" }));
    await userEvent.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: "取消" }));
    expect(api.deletePipeline).not.toHaveBeenCalled();
  });

  it("a busy line: the server's 409 reason is shown", async () => {
    const err = new ApiRequestError(409, "這條線正在處理 task-006，等它結束再刪", []);
    mount([MAIN, FAST], stubApi({ deletePipeline: vi.fn().mockRejectedValue(err) }));
    await userEvent.click(screen.getByRole("button", { name: "刪除 快線" }));
    await userEvent.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: "刪除" }));
    expect(await screen.findByText("這條線正在處理 task-006，等它結束再刪")).toBeInTheDocument();
  });
});

describe("LinesPanel: replay", () => {
  it("plays the events the server would send", async () => {
    const r = fakeReplay();
    renderWith(<LinesPanel />, ready({ pipelines: [MAIN], agents: [agent("pm"), agent("swe"), agent("qa")] }), { mode: "replay", replay: r.handle });
    await userEvent.click(screen.getByRole("button", { name: "新增一條線" }));
    await userEvent.type(screen.getByLabelText(/^名稱/), "快線");
    await userEvent.click(screen.getByRole("button", { name: "加到最後" }));
    await userEvent.click(screen.getByRole("button", { name: "新增" }));
    expect(r.emitted).toEqual([
      expect.objectContaining({ event: "pipeline:updated", pipeline_id: "line-2", data: expect.objectContaining({ pipeline: { id: "line-2", name: "快線", seats: ["pm"], route: null, is_default: false } }) }),
    ]);
  });
});
