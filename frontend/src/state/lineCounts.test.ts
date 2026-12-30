import { describe, expect, it } from "vitest";
import { apply, ready } from "../test/factories";
import type { Snapshot, TaskRecord } from "../types/events";
import { factoryReducer, type FactoryState } from "./reducer";
import { selectLineCounts } from "./selectors";

const task = (id: string, status: TaskRecord["status"]): TaskRecord => ({
  id, title: id, priority: "medium", status, rework_count: 0, description: "", approval: "none", max_reworks: 3,
  created_at: "2026-12-29T00:00:00", updated_at: "2026-12-29T00:00:00", pm_output: null, swe_output: null, qa_output: null,
});
const line = (id: string, is_default: boolean) => ({ id, name: id, seats: ["pm", "swe", "qa"], pending_seats: null, is_default, route: null });
const two: Partial<Snapshot> = {
  pipelines: [line("main", true), line("fast", false)],
  tasks: [task("a", "done"), task("b", "done"), task("c", "failed"), task("d", "done"), task("e", "pending"), task("old", "done")],
  task_lines: { a: "main", b: "fast", c: "fast", d: "gone" },
};
const on = (s: FactoryState, event: string, data: unknown, pipeline_id: string) =>
  factoryReducer(s, { event, data, pipeline_id, now: 1 } as never);

describe("done and failed per line", () => {
  it("counts each finished task on the line it ran on; one without a run belongs to the default line", () => {
    const s = ready(two);
    expect(selectLineCounts(s, "main")).toEqual({ done: 2, failed: 0 }); // a, old
    expect(selectLineCounts(s, "fast")).toEqual({ done: 1, failed: 1 }); // b, c; d's line is gone
  });

  it("follows the events: a new result, and a rerun that moves to another line", () => {
    let s = ready(two);
    s = on(s, "task:created", { task: task("a", "in_progress"), queue_size: 0 }, "fast");
    expect(selectLineCounts(s, "main")).toEqual({ done: 1, failed: 0 });
    s = on(s, "task:failed", { task: task("a", "failed"), reason: "x", failed_count: 2 }, "fast");
    expect(selectLineCounts(s, "main")).toEqual({ done: 1, failed: 0 });
    expect(selectLineCounts(s, "fast")).toEqual({ done: 1, failed: 2 });
  });

  it("starts a line added while the page is open at zero", () => {
    let s = ready({ tasks: [task("a", "done")] });
    s = apply(s, "pipeline:updated", { pipeline: { id: "fast", name: "快線", seats: ["pm"], is_default: false, route: null }, agents: Object.values(s.agents) } as never);
    expect(selectLineCounts(s, "fast")).toEqual({ done: 0, failed: 0 });
    expect(selectLineCounts(s, "main")).toEqual({ done: 1, failed: 0 });
  });
});
