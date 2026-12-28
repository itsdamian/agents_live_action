// Several lines, one floor each (live-action-hud plan 10.1, 10.2a E-e, §11.5; F16): a desk per line
// and seat, events routed by the envelope's `pipeline_id` (none = the default line, so old
// recordings play as before), floors stacked on wide screens and tabbed on a phone.

import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Stage } from "../components/stage/Stage";
import { agent, ready, snapshot, summary } from "../test/factories";
import type { EventDataMap, EventName, PipelineView } from "../types/events";
import { deskKey, defaultLineId, lineOf, seatOf } from "./deskKey";
import { StaticFactoryProvider } from "./FactoryProvider";
import { factoryReducer, type FactoryState } from "./reducer";
import { selectBusyFloors, selectDeskKeys, selectDeskViews } from "./selectors";

const MAIN: PipelineView = { id: "main", name: "主線", seats: ["pm", "swe", "qa"], pending_seats: null, is_default: true };
const BUGS: PipelineView = { id: "bugs", name: "修 bug 線", seats: ["swe", "qa"], pending_seats: null, is_default: false };

function two(over: Partial<Parameters<typeof snapshot>[0]> = {}): FactoryState {
  return ready({ pipelines: [MAIN, BUGS], ...over });
}

function on<E extends EventName>(s: FactoryState, event: E, data: EventDataMap[E], line?: string, now = 0): FactoryState {
  return factoryReducer(s, { event, data, now, ...(line ? { pipeline_id: line } : {}) } as never);
}

const working = (station: string) => ({ station, status: "working" as const, task: summary("t1") });

describe("desk keys", () => {
  it("the default line keeps plain seat ids; another line prefixes its id", () => {
    expect(deskKey("main", "swe", "main")).toBe("swe");
    expect(deskKey(undefined, "swe", "main")).toBe("swe");
    expect(deskKey("bugs", "swe", "main")).toBe("bugs/swe");
    expect(seatOf("bugs/swe")).toBe("swe");
    expect(seatOf("swe")).toBe("swe");
    expect([lineOf("bugs/swe", "main"), lineOf("swe", "main")]).toEqual(["bugs", "main"]);
    // A recording from before several lines has no is_default: the first line is the default.
    expect(defaultLineId([{ ...BUGS, is_default: undefined }, { ...MAIN, is_default: undefined }])).toBe("bugs");
    expect(defaultLineId([BUGS, MAIN])).toBe("main");
  });
});

describe("reducer: one desk per line and seat", () => {
  it("the same agent on two lines has a desk on each floor", () => {
    const s = two();
    expect(Object.keys(s.desks).sort()).toEqual(["bugs/qa", "bugs/swe", "pm", "qa", "swe"]);
    expect(selectDeskKeys(s, "bugs")).toEqual(["bugs/swe", "bugs/qa"]);
    expect(selectDeskViews(s, "bugs").map((v) => [v.id, v.seat, v.pipelineId, v.agent?.id])).toEqual([
      ["bugs/swe", "swe", "bugs", "swe"],
      ["bugs/qa", "qa", "bugs", "qa"],
    ]);
  });

  it("an event of another line moves that floor's desk and its note; one without a line moves the default floor", () => {
    let s = on(two(), "task:created", { task: summary("t1"), queue_size: 0 }, "bugs");
    expect(s.notes["t1"]).toMatchObject({ pipelineId: "bugs", at: "inbox" });
    s = on(s, "station:update", working("swe"), "bugs");
    expect(s.desks["bugs/swe"]!.state).toBe("working");
    expect(s.desks["swe"]!.state).toBe("idle");
    expect(s.notes["t1"]).toMatchObject({ pipelineId: "bugs", at: "bugs/swe" });
    s = on(s, "agent:phase", { task_id: "t1", station: "swe", step: 1, of: 3, phase: "intake", text: "讀任務", passed: null, rework_target: null }, "bugs");
    expect(s.desks["bugs/swe"]!.text).toBe("讀任務");
    expect(s.recent["bugs/swe"]?.[0]).toMatchObject({ kind: "start", taskId: "t1" });
    expect(s.recent["swe"]).toBeUndefined();

    const old = on(two(), "station:update", working("swe"));
    expect(old.desks["swe"]!.state).toBe("working");
    expect(old.desks["bugs/swe"]!.state).toBe("idle");
  });

  it("a gate on another line waits at that floor's desk; approving it frees that desk", () => {
    let s = on(two(), "station:update", working("qa"), "bugs");
    s = on(s, "task:awaiting_approval", { task: summary("t1"), station: "qa", approval: "after_qa" }, "bugs");
    expect(s.awaiting["t1"]).toMatchObject({ pipelineId: "bugs", station: "qa" });
    expect(s.desks["bugs/qa"]!.state).toBe("waiting");
    expect(selectDeskViews(s, "bugs").find((v) => v.seat === "qa")!.gate).not.toBeNull();
    expect(selectDeskViews(s, "main").find((v) => v.seat === "qa")!.gate).toBeNull();
    s = on(s, "task:approved", { task: summary("t1"), station: "qa" }, "bugs");
    expect(s.desks["bugs/qa"]!.state).not.toBe("waiting");
  });

  it("only the idle desks of the finished task's floor cheer", () => {
    let s = on(two(), "station:update", working("swe"), "bugs");
    s = on(s, "station:update", { station: "swe", status: "done", task: summary("t1"), success: true, error: null, execution_time: 1 }, "bugs", 10);
    s = on(s, "task:completed", { task: summary("t1", "done"), done_count: 1, deliverables: [] }, "bugs", 20);
    expect(s.desks["bugs/qa"]!.state).toBe("cheer");
    expect(s.desks["pm"]!.state).toBe("idle");
    expect(s.notes["t1"]).toMatchObject({ pipelineId: "bugs", at: "outbox" });
  });

  it("a snapshot puts each line's stations on its own floor", () => {
    const s = two({
      pipelines: [
        { ...MAIN, stations: { pm: { status: "idle", task_id: null, task_title: null } } },
        { ...BUGS, stations: { swe: { status: "working", task_id: "t9", task_title: "修登入" }, qa: { status: "idle", task_id: null, task_title: null } } },
      ],
      live: { swe: { task_id: "t9", phase: "thinking", text: "思考中…" } },
    });
    expect(s.desks["bugs/swe"]).toMatchObject({ state: "working", taskId: "t9", text: "思考中…" });
    expect(s.desks["swe"]!.state).toBe("idle");
    expect(s.notes["t9"]).toMatchObject({ pipelineId: "bugs", at: "bugs/swe" });
  });

  it("a gate in the snapshot belongs to the line whose station shows it waiting", () => {
    const s = two({
      pipelines: [MAIN, { ...BUGS, stations: { qa: { status: "awaiting_approval", task_id: "t3", task_title: "x" } } }],
      pipeline: { ...snapshot().pipeline, awaiting_approval: [{ task: summary("t3", "awaiting_approval"), station: "qa", approval: "after_qa" }] },
    });
    expect(s.awaiting["t3"]!.pipelineId).toBe("bugs");
    expect(s.desks["bugs/qa"]!.state).toBe("waiting");
    expect(s.desks["qa"]!.state).toBe("idle");
  });

  it("a line can join, gain a seat and go away", () => {
    let s = ready();
    s = on(s, "pipeline:updated", { pipeline: { id: "bugs", name: "修 bug 線", seats: ["swe"] }, agents: snapshot().agents }, "bugs");
    expect(s.pipelines.map((p) => [p.id, p.is_default])).toEqual([["main", undefined], ["bugs", undefined]]);
    expect(defaultLineId(s.pipelines)).toBe("main");
    expect(s.desks["bugs/swe"]).toBeDefined();
    s = on(s, "agent:joined", { agent: agent("qa"), pipeline_id: "bugs", position: 1 }, "bugs");
    expect(s.desks["bugs/qa"]!.state).toBe("hello");
    expect(s.desks["qa"]!.state).toBe("idle");
    s = on(s, "pipeline:removed", { pipeline_id: "bugs" }, "bugs");
    expect(s.pipelines.map((p) => p.id)).toEqual(["main"]);
    expect(s.desks["bugs/swe"]!.state).toBe("leaving");
    expect(s.desks["swe"]!.state).toBe("idle");
  });

  it("floors with something going on", () => {
    const s = on(two(), "station:update", working("swe"), "bugs");
    expect([...selectBusyFloors(s)]).toEqual(["bugs"]);
  });
});

// ---- the stage --------------------------------------------------------------

function renderStage(state: FactoryState) {
  const utils = render(
    <StaticFactoryProvider state={state}>
      <Stage />
    </StaticFactoryProvider>,
  );
  return { ...utils, rerenderWith: (s: FactoryState) => utils.rerender(<StaticFactoryProvider state={s}><Stage /></StaticFactoryProvider>) };
}

const desks = (c: HTMLElement) => [...c.querySelectorAll("[data-desk]")].map((e) => e.getAttribute("data-desk"));

describe("Stage with several floors", () => {
  const original = window.innerWidth;
  afterEach(() => {
    window.innerWidth = original;
  });

  it("stacks every floor with its name on a wide screen", () => {
    window.innerWidth = 1280;
    const { container } = renderStage(two());
    expect(screen.queryByRole("tablist")).toBeNull();
    expect(desks(container)).toEqual(["pm", "swe", "qa", "bugs/swe", "bugs/qa"]);
    expect(screen.getAllByRole("heading", { level: 3 }).map((h) => h.textContent)).toEqual(["主線", "修 bug 線"]);
    // The second floor is its own group with the agents' names on its desks.
    expect(within(screen.getByRole("group", { name: "修 bug 線" })).getByRole("group", { name: /^SWE：/ })).toBeInTheDocument();
  });

  it("shows one floor at a time on a phone, with tabs and a dot on a busy floor", async () => {
    window.innerWidth = 375;
    const { container, rerenderWith } = renderStage(two());
    const tabs = screen.getAllByRole("tab");
    expect(tabs.map((t) => t.textContent)).toEqual(["主線", "修 bug 線"]);
    expect(tabs[0]).toHaveAttribute("aria-selected", "true");
    expect(desks(container)).toEqual(["pm", "swe", "qa"]);
    expect(screen.queryByTestId("floor-dot")).toBeNull();

    // Something happens on the other floor: its tab gets a dot.
    rerenderWith(on(two(), "station:update", working("swe"), "bugs"));
    expect(screen.getByRole("tab", { name: "修 bug 線（有動靜）" })).toBeInTheDocument();
    expect(screen.getByTestId("floor-dot")).toBeInTheDocument();

    await act(async () => {
      await userEvent.click(screen.getByRole("tab", { name: /修 bug 線/ }));
    });
    expect(screen.getByRole("tab", { name: "修 bug 線" })).toHaveAttribute("aria-selected", "true");
    expect(desks(container)).toEqual(["bugs/swe", "bugs/qa"]);
    expect(screen.queryByTestId("floor-dot")).toBeNull(); // the main floor is idle
  });

  it("one floor: no tabs, no heading, desks as before", () => {
    window.innerWidth = 375;
    const { container } = renderStage(ready());
    expect(screen.queryByRole("tablist")).toBeNull();
    expect(screen.queryByRole("heading", { level: 3 })).toBeNull();
    expect(desks(container)).toEqual(["pm", "swe", "qa"]);
  });
});
