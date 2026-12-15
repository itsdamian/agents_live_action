// Choosing a line (F16b): the task form, the add-agent form and the bench name the line when the
// project has several; with one line nothing changes. A seat change waits only for its own line's
// task in replay too.

import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useLineup } from "../../hooks/useLineup";
import { agent, apply, ready, summary } from "../../test/factories";
import { fakeReplay, renderWith, stubApi } from "../../test/render";
import type { PipelineView } from "../../types/events";
import { AddAgentForm } from "../roster/AddAgentForm";
import { Bench } from "../roster/Bench";
import { PanelsProvider } from "./PanelsContext";
import { TaskForm } from "./TaskForm";

const MAIN: PipelineView = { id: "main", name: "主線", seats: ["pm", "swe", "qa"], pending_seats: null, is_default: true, route: null };
const FAST: PipelineView = { id: "fast", name: "快線", seats: ["pm", "swe"], pending_seats: null, is_default: false, route: { priority_in: ["critical"] } };
const two = () => ready({ pipelines: [MAIN, FAST] });
const created = { task: { id: "task-009", title: "x", priority: "medium", status: "pending", rework_count: 0 } };

describe("TaskForm: the line", () => {
  const mount = (state = two(), api = stubApi({ createTask: vi.fn().mockResolvedValue(created) })) => {
    renderWith(<PanelsProvider initial={{ kind: "task-form" }}><TaskForm /></PanelsProvider>, state, { api, projectId: "demo" });
    return api;
  };

  it("one line: no choice, no `pipeline` sent", async () => {
    const api = mount(ready());
    expect(screen.queryByLabelText("生產線")).toBeNull();
    await userEvent.type(screen.getByLabelText("標題"), "x");
    await userEvent.click(screen.getByRole("button", { name: "派出任務" }));
    expect(vi.mocked(api.createTask).mock.calls[0]![1]).not.toHaveProperty("pipeline");
  });

  it("by rule (the default): previews the line and sends none", async () => {
    const api = mount();
    expect(screen.getByLabelText("生產線")).toHaveValue("");
    expect(screen.getByText("依目前的標題與優先序，會走「主線」。")).toBeInTheDocument();
    await userEvent.selectOptions(screen.getByLabelText("優先序"), "緊急");
    expect(screen.getByText("依目前的標題與優先序，會走「快線」。")).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("標題"), "x");
    await userEvent.click(screen.getByRole("button", { name: "派出任務" }));
    expect(vi.mocked(api.createTask).mock.calls[0]![1]).not.toHaveProperty("pipeline");
  });

  it("a line chosen is sent", async () => {
    const api = mount();
    await userEvent.selectOptions(screen.getByLabelText("生產線"), "快線");
    await userEvent.type(screen.getByLabelText("標題"), "x");
    await userEvent.click(screen.getByRole("button", { name: "派出任務" }));
    expect(api.createTask).toHaveBeenCalledWith("demo", expect.objectContaining({ pipeline: "fast" }));
  });
});

describe("AddAgentForm: the line", () => {
  it("lists the seats of the line chosen and seats the agent there", async () => {
    const api = stubApi({ createAgent: vi.fn().mockResolvedValue({ agent: agent("designer"), effective: "now" }) });
    renderWith(<AddAgentForm />, two(), { api, projectId: "demo" });
    await userEvent.selectOptions(screen.getByLabelText("坐哪條線"), "快線");
    const seat = screen.getByLabelText("座位");
    expect(within(seat).getAllByRole("option").map((o) => o.textContent)).toEqual(["排最前面", "坐在 PM 後面", "坐在 SWE 後面"]);
    await userEvent.type(screen.getByLabelText(/^名字/), "Designer");
    await userEvent.type(screen.getByLabelText(/^負責什麼/), "畫介面");
    await userEvent.type(screen.getByLabelText(/^給他的指示/), "你是設計師");
    await userEvent.click(screen.getByRole("button", { name: "請他上工" }));
    expect(api.createAgent).toHaveBeenCalledWith("demo", expect.objectContaining({ pipeline_id: "fast", after: "swe" }));
  });

  it("one line: no choice, no `pipeline_id` sent", async () => {
    const api = stubApi({ createAgent: vi.fn().mockResolvedValue({ agent: agent("designer"), effective: "now" }) });
    renderWith(<AddAgentForm />, ready(), { api, projectId: "demo" });
    expect(screen.queryByLabelText("坐哪條線")).toBeNull();
    await userEvent.type(screen.getByLabelText(/^名字/), "Designer");
    await userEvent.type(screen.getByLabelText(/^負責什麼/), "畫介面");
    await userEvent.type(screen.getByLabelText(/^給他的指示/), "你是設計師");
    await userEvent.click(screen.getByRole("button", { name: "請他上工" }));
    expect(vi.mocked(api.createAgent).mock.calls[0]![1]).not.toHaveProperty("pipeline_id");
  });
});

describe("Bench: the line to sit back on", () => {
  it("seats the agent at the end of the line chosen", async () => {
    const api = stubApi({ putPipeline: vi.fn().mockResolvedValue({ pipeline: FAST, effective: "now" }) });
    const state = ready({ pipelines: [MAIN, FAST], agents: [agent("pm"), agent("swe"), agent("qa"), agent("writer")] });
    renderWith(<Bench />, state, { api, projectId: "demo" });
    await userEvent.selectOptions(screen.getByLabelText("回座到"), "快線");
    await userEvent.click(screen.getByRole("button", { name: "回座" }));
    expect(api.putPipeline).toHaveBeenCalledWith("demo", "fast", { seats: ["pm", "swe", "writer"] });
  });
});

function RemoveProbe({ line }: { line: string }) {
  const lineup = useLineup();
  return <button type="button" onClick={() => void lineup.removeSeat("swe", line)}>remove</button>;
}

describe("useLineup: a seat change is about one line", () => {
  it("live: the desk's line is the one changed", async () => {
    const api = stubApi({ putPipeline: vi.fn().mockResolvedValue({ pipeline: FAST, effective: "now" }) });
    renderWith(<RemoveProbe line="fast" />, two(), { api, projectId: "demo" });
    await userEvent.click(screen.getByRole("button", { name: "remove" }));
    expect(api.putPipeline).toHaveBeenCalledWith("demo", "fast", { seats: ["pm"] });
  });

  it("replay: a task on another line does not hold the change back", async () => {
    const r = fakeReplay();
    const busyMain = apply(two(), "station:update", { station: "pm", status: "working", task: summary("t1") });
    renderWith(<RemoveProbe line="fast" />, busyMain, { mode: "replay", replay: r.handle });
    await userEvent.click(screen.getByRole("button", { name: "remove" }));
    expect(r.emitted.map((e) => [e.event, e.pipeline_id])).toEqual([["agent:left", "fast"], ["pipeline:updated", "fast"]]);
  });

  it("replay: the line's own task holds it back (pipeline:pending for that line)", async () => {
    const r = fakeReplay();
    const busyMain = apply(two(), "station:update", { station: "pm", status: "working", task: summary("t1") });
    renderWith(<RemoveProbe line="main" />, busyMain, { mode: "replay", replay: r.handle });
    await userEvent.click(screen.getByRole("button", { name: "remove" }));
    expect(r.emitted).toEqual([expect.objectContaining({ event: "pipeline:pending", pipeline_id: "main", data: expect.objectContaining({ task_id: "t1" }) })]);
  });
});
