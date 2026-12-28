// Lines in the HUD (F16b): rules in words, the line a task would take, the panel's checks, and the
// replay server's answers for several lines.

import { apply, ready, summary } from "../test/factories";
import type { PipelineView } from "../types/events";
import {
  fakeCreateAgent,
  fakeCreatePipeline,
  fakeDeleteAgent,
  fakeDeletePipeline,
  fakeSetSeats,
  fakeUpdatePipeline,
  finalLine,
  pendingEvent,
} from "./fakeServer";
import { describeRoute, lineText, previewLine, routeMatches, routeOf, validateLineForm } from "./lines";
import { selectLineTaskId } from "../state/selectors";

const MAIN: PipelineView = { id: "main", name: "主線", seats: ["pm", "swe", "qa"], pending_seats: null, is_default: true, route: null };
const FAST: PipelineView = { id: "fast", name: "快線", seats: ["pm", "swe"], pending_seats: null, is_default: false, route: { priority_in: ["critical"] } };
const DOCS: PipelineView = { id: "docs", name: "文件線", seats: ["swe"], pending_seats: null, is_default: false, route: { title_regex: "^docs" } };
const two = () => ready({ pipelines: [MAIN, FAST] });
const names = (events: { event: string }[]) => events.map((e) => e.event);

describe("rules", () => {
  it("say in words what a line takes", () => {
    expect(describeRoute(null)).toBeNull();
    expect(describeRoute({})).toBeNull();
    expect(describeRoute({ priority_in: ["critical", "high"] })).toBe("優先序是 緊急、高");
    expect(describeRoute({ priority_in: ["low"], title_regex: "docs" })).toBe("優先序是 低，且標題符合 /docs/");
  });

  it("match like the server: every key given, title case-insensitive, a bad pattern never", () => {
    expect(routeMatches(null, "x", "high")).toBe(false);
    expect(routeMatches({ priority_in: ["high"] }, "x", "high")).toBe(true);
    expect(routeMatches({ priority_in: ["high"] }, "x", "low")).toBe(false);
    expect(routeMatches({ title_regex: "hotfix" }, "HOTFIX login", "low")).toBe(true);
    expect(routeMatches({ title_regex: "hotfix", priority_in: ["high"] }, "hotfix", "low")).toBe(false);
    expect(routeMatches({ title_regex: "(" }, "(", "low")).toBe(false);
  });

  it("preview the line: the first non-default line whose rule matches, else the default", () => {
    const lines = [MAIN, FAST, DOCS];
    expect(previewLine(lines, "docs: readme", "critical")).toBe("fast");
    expect(previewLine(lines, "docs: readme", "low")).toBe("docs");
    expect(previewLine(lines, "login", "low")).toBe("main");
    // The default line's own rule is never used.
    expect(previewLine([{ ...MAIN, route: { priority_in: ["low"] } }, FAST], "x", "low")).toBe("main");
  });

  it("are built from the form: none when nothing is filled, priorities in their usual order", () => {
    expect(routeOf({ priorityIn: [], titleRegex: "" })).toBeNull();
    expect(routeOf({ priorityIn: ["critical", "low"], titleRegex: "" })).toEqual({ priority_in: ["low", "critical"] });
    expect(routeOf({ priorityIn: [], titleRegex: "x" })).toEqual({ title_regex: "x" });
  });
});

describe("the line form", () => {
  const ok = { id: "", name: "快線", priorityIn: [], titleRegex: "" };

  it("accepts a name alone (the server makes the id)", () => {
    expect(validateLineForm(ok, ["main"], true)).toEqual({});
  });

  it.each([
    [{ name: " " }, "name", "要填"],
    [{ name: "x".repeat(41) }, "name", "40"],
    [{ id: "Fast" }, "id", "小寫"],
    [{ id: "f" }, "id", "2–24"],
    [{ id: "main" }, "id", "已經有了"],
    [{ titleRegex: "(" }, "titleRegex", "正規表示式"],
    [{ titleRegex: "x".repeat(201) }, "titleRegex", "200"],
  ] as const)("refuses %o", (over, key, fragment) => {
    const errors = validateLineForm({ ...ok, ...over }, ["main"], true);
    expect(errors[key]).toContain(fragment);
  });

  it("does not check the id of a line being edited", () => {
    expect(validateLineForm({ ...ok, id: "main" }, ["main"], false)).toEqual({});
  });
});

describe("a task's line in its detail", () => {
  it("is the line it named, else by rule with the line its newest run was on", () => {
    const lines = [MAIN, FAST];
    expect(lineText({ pipeline_id: "fast" }, [], lines)).toBe("快線（指定）");
    expect(lineText({}, [{ pipeline_id: "fast" }, { pipeline_id: "main" }], lines)).toBe("依規則（這次跑在「快線」）");
    expect(lineText({}, [], lines)).toBe("依規則");
    expect(lineText({ pipeline_id: "gone" }, [], lines)).toBe("gone（指定）");
  });
});

describe("replay server with several lines", () => {
  it("changes the seats of the line named, and names its rule and default (Task 43b)", () => {
    const events = fakeSetSeats(two(), ["pm", "swe", "qa"], "fast");
    expect(names(events)).toEqual(["agent:joined", "pipeline:updated"]);
    expect(events.every((e) => e.pipeline_id === "fast")).toBe(true);
    const last = events[1]!;
    expect(last.event === "pipeline:updated" && last.data.pipeline).toEqual({
      id: "fast", name: "快線", seats: ["pm", "swe", "qa"], route: { priority_in: ["critical"] }, is_default: false,
    });
    expect(finalLine(events)).toBe("fast");
  });

  it("with one line sends the lineup as before (no rule, no default)", () => {
    const last = fakeSetSeats(ready(), ["pm", "swe"]).at(-1)!;
    expect(last.event === "pipeline:updated" && Object.keys(last.data.pipeline)).toEqual(["id", "name", "seats"]);
  });

  it("seats a new agent on the line named; `after` must be on that line", () => {
    const { events } = fakeCreateAgent(two(), { displayName: "Designer", duty: "畫", kind: "make", look: "beret", llm: null, after: "swe" }, "fast");
    expect(events[0]).toMatchObject({ event: "agent:joined", pipeline_id: "fast", data: { pipeline_id: "fast", position: 2 } });
    expect(() =>
      fakeCreateAgent(two(), { displayName: "D", duty: "畫", kind: "make", look: "beret", llm: null, after: "qa" }, "fast"),
    ).toThrow(/不合格/);
  });

  it("deletes an agent off every line it sits on", () => {
    const events = fakeDeleteAgent(two(), "swe");
    expect(events.map((e) => [e.event, e.pipeline_id])).toEqual([
      ["agent:left", "main"], ["agent:left", "fast"], ["pipeline:updated", "main"], ["pipeline:updated", "fast"],
    ]);
  });

  it("adds a line (an id made when none is given), never a fourth", () => {
    const { pipeline, events } = fakeCreatePipeline(ready(), { name: " 快線 ", seats: ["pm", "swe"], route: { priority_in: ["critical"] } });
    expect(pipeline).toMatchObject({ id: "line-2", name: "快線", is_default: false });
    expect(events[0]).toMatchObject({ event: "pipeline:updated", pipeline_id: "line-2", data: { pipeline: { route: { priority_in: ["critical"] }, is_default: false } } });
    expect(() => fakeCreatePipeline(two(), { id: "fast", name: "x", seats: ["pm"] })).toThrow(/已經有了/);
    expect(() => fakeCreatePipeline(ready({ pipelines: [MAIN, FAST, DOCS] }), { name: "x", seats: ["pm"] })).toThrow(/最多 3/);
  });

  it("renames a line or changes its rule, keeping its seats", () => {
    const [e] = fakeUpdatePipeline(two(), "fast", { name: "急件線", route: null });
    expect(e!.event === "pipeline:updated" && e!.data.pipeline).toEqual({ id: "fast", name: "急件線", seats: ["pm", "swe"], route: null, is_default: false });
  });

  it("removes a line, but not the default one nor one with a task on it", () => {
    expect(fakeDeletePipeline(two(), "fast", null)).toEqual([{ event: "pipeline:removed", pipeline_id: "fast", data: { pipeline_id: "fast" } }]);
    expect(() => fakeDeletePipeline(two(), "main", null)).toThrow(/預設/);
    expect(() => fakeDeletePipeline(two(), "fast", "t1")).toThrow(/t1/);
  });

  it("a waiting change names its line", () => {
    expect(pendingEvent(["pm"], "t1", "fast")).toMatchObject({ pipeline_id: "fast", data: { pipeline_id: "fast" } });
  });
});

describe("the task a line is busy with", () => {
  it("is that line's own task; another line's does not count", () => {
    let s = two();
    s = apply(s, "station:update", { station: "pm", status: "working", task: summary("t1") });
    expect(selectLineTaskId(s, "main")).toBe("t1");
    expect(selectLineTaskId(s, "fast")).toBeNull();
  });
});
