// Two lines running at once (live-action-hud plan 10.2, 10.2a E-e, AC-MP3; F17): every event goes to
// its line's floor by the envelope's `pipeline_id`, the same agent's two desks move independently,
// each floor flies its own note at the same time, and a floor's finished note is not swept away by
// another floor's new task. `recorded-parallel` is a real backend run (FORCE_MOCK): a critical task
// on 快線 and a medium one on 主線, interleaved.

import { act, render } from "@testing-library/react";
import { afterEach, beforeEach, vi } from "vitest";
import recordedParallel from "../../public/replay/recorded-parallel.jsonl?raw";
import { Stage } from "../components/stage/Stage";
import { parseReplayText } from "../net/guards";
import { apply, ready, summary } from "../test/factories";
import type { EventDataMap, EventName, PipelineView } from "../types/events";
import { StaticFactoryProvider } from "./FactoryProvider";
import { factoryReducer, initialState, type FactoryState } from "./reducer";

const MAIN: PipelineView = { id: "main", name: "主線", seats: ["pm", "swe", "qa"], pending_seats: null, is_default: true };
const FAST: PipelineView = { id: "fast", name: "快線", seats: ["pm", "swe"], pending_seats: null, is_default: false };

function on<E extends EventName>(s: FactoryState, event: E, data: EventDataMap[E], line?: string, now = 0): FactoryState {
  return factoryReducer(s, { event, data, now, ...(line ? { pipeline_id: line } : {}) } as never);
}

/** Play the recording up to (and including) the first line `stop` matches; the whole file without one. */
function play(stop?: (line: { event: string; pipeline_id?: string; data: Record<string, unknown> }) => boolean): FactoryState {
  const { lines } = parseReplayText(recordedParallel);
  let s = initialState("example-project");
  for (const line of lines) {
    const { t, ...event } = line;
    s = factoryReducer(s, { ...event, now: t } as never);
    if (stop?.(event as never)) break;
  }
  return s;
}

const working = (station: string, line: string) => (e: { event: string; pipeline_id?: string; data: Record<string, unknown> }) =>
  e.event === "station:update" && e.pipeline_id === line && e.data.station === station && e.data.status === "working";

describe("recorded-parallel: two lines at once, each on its floor", () => {
  it("the recording has both lines and names a line on every task event", () => {
    const { lines } = parseReplayText(recordedParallel);
    expect(lines[0]!.event === "snapshot" && lines[0]!.data.pipelines.map((p) => p.id)).toEqual(["main", "fast"]);
    const taskEvents = lines.filter((l) => l.event.startsWith("task:") || l.event === "station:update" || l.event === "run:executed");
    expect(taskEvents.length).toBeGreaterThan(10);
    expect(taskEvents.every((l) => l.pipeline_id === "main" || l.pipeline_id === "fast")).toBe(true);
  });

  it("both PMs work at once, each on its own floor with its own note", () => {
    const s = play(working("pm", "main"));
    const fast = Object.values(s.notes).find((n) => n.pipelineId === "fast")!;
    const main = Object.values(s.notes).find((n) => n.pipelineId === "main" && n.at !== "outbox")!;
    expect([fast.at, main.at]).toEqual(["fast/pm", "pm"]);
    expect(fast.taskId).not.toBe(main.taskId);
    expect(s.desks["fast/pm"]).toMatchObject({ state: "working", taskId: fast.taskId });
    expect(s.desks["pm"]).toMatchObject({ state: "working", taskId: main.taskId });
  });

  it("the same agent (SWE) has a desk on each floor, working on different tasks (AC-MP3)", () => {
    const s = play(working("swe", "main"));
    expect(s.desks["fast/swe"]!.taskId).not.toBe(s.desks["swe"]!.taskId);
    expect(s.desks["fast/swe"]!.state).toBe("working");
    expect(s.desks["swe"]!.state).toBe("working");
  });

  it("the execution station's pass is on 主線's task; 快線 has none", () => {
    const s = play();
    const mainTask = Object.values(s.notes).find((n) => n.pipelineId === "main")!.taskId;
    const fastTask = Object.values(s.notes).find((n) => n.pipelineId === "fast")!.taskId;
    expect(s.executions[mainTask]?.map((e) => e.station)).toEqual(["runner"]);
    expect(s.executions[fastTask]).toBeUndefined();
  });

  it("at the end both notes are in their floors' outboxes and every desk is idle again", () => {
    const s = play();
    const notes = Object.values(s.notes).filter((n) => n.title.startsWith("[demo]"));
    expect(notes.map((n) => [n.pipelineId, n.at, n.tone]).sort()).toEqual([["fast", "outbox", "ok"], ["main", "outbox", "ok"]]);
    expect(Object.values(s.awaiting)).toEqual([]);
  });
});

describe("a finished note and another floor's new task", () => {
  const two = () => ready({ pipelines: [MAIN, FAST] });
  const done = () => {
    let s = on(two(), "task:created", { task: summary("t1", "pending"), queue_size: 0 }, "fast");
    s = on(s, "station:update", { station: "pm", status: "working", task: summary("t1") }, "fast");
    return on(s, "task:completed", { task: summary("t1", "done"), done_count: 1, deliverables: [] }, "fast");
  };

  it("another floor's task leaves it resting in its outbox", () => {
    const s = on(done(), "task:created", { task: summary("t2", "pending"), queue_size: 0 }, "main");
    expect(s.notes["t1"]).toMatchObject({ at: "outbox", pipelineId: "fast" });
    expect(s.notes["t2"]).toMatchObject({ at: "inbox", pipelineId: "main" });
  });

  it("a new task on the same floor still clears it", () => {
    const s = on(done(), "task:created", { task: summary("t2", "pending"), queue_size: 0 }, "fast");
    expect(s.notes["t1"]).toBeUndefined();
  });

  it("one line (no envelope line, an old recording): a new task clears the finished note as before", () => {
    let s = apply(ready(), "task:created", { task: summary("t1", "pending"), queue_size: 0 });
    s = apply(s, "task:completed", { task: summary("t1", "done"), done_count: 1, deliverables: [] });
    s = apply(s, "task:created", { task: summary("t2", "pending"), queue_size: 0 });
    expect(Object.keys(s.notes)).toEqual(["t2"]);
  });
});

// ---- two notes in flight at once -------------------------------------------------------------------

// Fake layout: each floor's spots at known places; the stage starts at (100, 50).
const SPOTS: Record<string, { left: number; top: number }> = {
  "main:inbox": { left: 150, top: 200 },
  "main:pm": { left: 300, top: 180 },
  "main:swe": { left: 480, top: 180 },
  "fast:inbox": { left: 150, top: 500 },
  "fast:fast/pm": { left: 300, top: 480 },
  "fast:fast/swe": { left: 480, top: 480 },
};
const animate = vi.fn();

beforeEach(() => {
  animate.mockReset().mockImplementation(() => ({ cancel: vi.fn(), playState: "finished", onfinish: null }));
  Object.defineProperty(HTMLElement.prototype, "animate", { configurable: true, writable: true, value: animate });
  vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(function (this: Element) {
    const spot = this.getAttribute("data-spot");
    const floor = this.closest("[data-floor]")?.getAttribute("data-floor");
    const p = spot ? SPOTS[`${floor}:${spot}`] : this.matches("section") ? { left: 100, top: 50 } : undefined;
    return { left: p?.left ?? 0, top: p?.top ?? 0, width: 0, height: 0, right: 0, bottom: 0, x: 0, y: 0, toJSON: () => ({}) } as DOMRect;
  });
  vi.stubGlobal("matchMedia", () => ({ matches: false, addEventListener: () => {}, removeEventListener: () => {} }));
});
afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("Stage: one note flying on each floor at the same time", () => {
  const note = (task: string) => document.querySelector<HTMLElement>(`[data-task="${task}"]`)!;
  const mount = (s: FactoryState) => render(<StaticFactoryProvider state={s}><Stage /></StaticFactoryProvider>);

  it("each note starts at its own floor's inbox and flies to its own floor's desk", () => {
    let s = ready({ pipelines: [MAIN, FAST] });
    s = on(s, "task:created", { task: summary("task-012", "pending"), queue_size: 0 }, "fast", 1);
    s = on(s, "task:created", { task: summary("task-013", "pending"), queue_size: 0 }, "main", 1);
    const r = mount(s);
    expect(note("task-012").style.transform).toBe("translate(50px, 450px)"); // 快線's inbox
    expect(note("task-013").style.transform).toBe("translate(50px, 150px)"); // 主線's inbox
    expect(animate).not.toHaveBeenCalled();

    s = on(s, "station:update", { station: "pm", status: "working", task: summary("task-012") }, "fast", 2);
    s = on(s, "station:update", { station: "pm", status: "working", task: summary("task-013") }, "main", 2);
    act(() => r.rerender(<StaticFactoryProvider state={s}><Stage /></StaticFactoryProvider>));

    expect(note("task-012").style.transform).toBe("translate(200px, 430px)");
    expect(note("task-013").style.transform).toBe("translate(200px, 130px)");
    // Two flights, both started in the same render: neither waits for the other.
    expect(animate).toHaveBeenCalledTimes(2);
    const flights = animate.mock.contexts.map((el, i) => [(el as HTMLElement).dataset.task, animate.mock.calls[i]![0][0].transform]);
    expect(flights.sort()).toEqual([["task-012", "translate(50px, 450px)"], ["task-013", "translate(50px, 150px)"]]);
  });
});
