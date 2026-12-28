// `pipeline:updated` with several lines names the line's rule and default (Task 43b; F16b): the
// state keeps them, so the lines panel shows a rule changed elsewhere. With one line the event
// carries neither and the state keeps what it had.

import { agent, ready } from "../test/factories";
import type { EventDataMap, PipelineView } from "../types/events";
import { factoryReducer, type FactoryState } from "./reducer";

const MAIN: PipelineView = { id: "main", name: "主線", seats: ["pm", "swe", "qa"], pending_seats: null, is_default: true, route: null };
const FAST: PipelineView = { id: "fast", name: "快線", seats: ["pm", "swe"], pending_seats: null, is_default: false, route: { priority_in: ["critical"] } };
const AGENTS = [agent("pm"), agent("swe"), agent("qa")];

const updated = (s: FactoryState, pipeline: EventDataMap["pipeline:updated"]["pipeline"]) =>
  factoryReducer(s, { event: "pipeline:updated", data: { pipeline, agents: AGENTS }, now: 0, pipeline_id: pipeline.id } as never);
const line = (s: FactoryState, id: string) => s.pipelines.find((p) => p.id === id);

describe("pipeline:updated and a line's rule", () => {
  it("takes the rule and default the event names", () => {
    let s = ready({ pipelines: [MAIN, FAST] });
    s = updated(s, { id: "fast", name: "快線", seats: ["pm", "swe"], route: { title_regex: "hotfix" }, is_default: false });
    expect(line(s, "fast")).toMatchObject({ route: { title_regex: "hotfix" }, is_default: false });
    s = updated(s, { id: "fast", name: "快線", seats: ["pm", "swe"], route: null, is_default: false });
    expect(line(s, "fast")?.route).toBeNull();
  });

  it("a new line arrives with its rule", () => {
    const s = updated(ready({ pipelines: [MAIN] }), { id: "docs", name: "文件線", seats: ["swe"], route: { priority_in: ["low"] }, is_default: false });
    expect(line(s, "docs")).toMatchObject({ route: { priority_in: ["low"] }, is_default: false });
    expect(line(s, "main")?.is_default).toBe(true);
  });

  it("without them (one line) keeps what the line had", () => {
    let s = ready({ pipelines: [MAIN, FAST] });
    s = updated(s, { id: "fast", name: "快線", seats: ["pm"] });
    expect(line(s, "fast")).toMatchObject({ route: { priority_in: ["critical"] }, is_default: false, seats: ["pm"] });
  });
});
