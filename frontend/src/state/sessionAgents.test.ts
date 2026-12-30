// The desks of a session line (specs/claude-session-lines, Task 23).

import { validateEventData } from "../net/guards";
import { SESSION_DEFAULTS } from "../lib/sessionLine";
import { ready, snapshot } from "../test/factories";
import type { PipelineView, ServerEvent, TaskSummary } from "../types/events";
import { HELLO_MS, LEAVE_MS } from "./deskMachine";
import { factoryReducer, type FactoryState } from "./reducer";
import { selectDeskViews, selectHiddenSubs } from "./selectors";
import { SUB_DESKS } from "./sessionAgents";

const MAIN: PipelineView = { id: "main", name: "主線", seats: ["pm", "swe", "qa"], pending_seats: null, is_default: true, route: null };
const AI: PipelineView = { id: "ai", name: "AI 線", seats: ["lead"], pending_seats: null, is_default: false, route: null, mode: "session", session: { ...SESSION_DEFAULTS, lead_name: "隊長" }, running: null };
const task: TaskSummary = { id: "task-001", title: "x", priority: "medium", status: "in_progress", rework_count: 0 };

let now = 1000;
const send = (s: FactoryState, e: ServerEvent, at = now) => {
  expect(validateEventData(e.event, e.data)).toEqual([]);
  return factoryReducer(s, { ...e, pipeline_id: "ai", now: at });
};
const usage = (cost: number, session = "s1"): ServerEvent =>
  ({ event: "session:usage", data: { task_id: task.id, session_id: session, cost_usd: cost, budget_usd: 2 } });
const sub = (id: string, status = "working", action = "", session = "s1"): ServerEvent =>
  ({ event: "session:agent", data: { task_id: task.id, session_id: session, agent_id: id, name: `寫${id}`, role: "general-purpose", status, action, summary: "" } });
const start = () => send(ready({ pipelines: [MAIN, AI] }), usage(0));
const names = (s: FactoryState) => selectDeskViews(s, "ai").map((v) => v.agent?.display_name);

beforeEach(() => { now = 1000; });

it("a subagent arrives, works and leaves; the roster and the other line do not notice", () => {
  let s = send(start(), sub("a"));
  expect(names(s)).toEqual(["隊長", "寫a"]);
  expect(selectDeskViews(s, "ai")[1]!.desk.state).toBe("hello");
  s = factoryReducer(s, { type: "tick", now: now + HELLO_MS });
  expect(selectDeskViews(s, "ai")[1]!.desk).toMatchObject({ state: "working", taskId: task.id }); // not asleep
  s = send(s, sub("a", "working", "Edit src/a.py"));
  expect(selectDeskViews(s, "ai")[1]!.desk.text).toBe("Edit src/a.py");
  expect(s.recent["ai/~a"]![0]).toMatchObject({ kind: "action", detail: "Edit src/a.py" });
  s = send(s, sub("a", "done"));
  expect(selectDeskViews(s, "ai")[1]!.desk.state).toBe("leaving");
  s = factoryReducer(s, { type: "tick", now: now + LEAVE_MS });
  expect(names(s)).toEqual(["隊長"]);
  expect(s.subs).toEqual({});
  expect(selectDeskViews(s, "main")).toHaveLength(3);
  expect(Object.keys(s.agents)).not.toContain("lead");
});

it("shows what it costs until the task is over; whoever is left goes then", () => {
  let s = send(send(start(), sub("a")), usage(0.5));
  expect(selectDeskViews(s, "ai")[0]!.lead!.running).toMatchObject({ cost_usd: 0.5, budget_usd: 2 });
  s = send(s, { event: "task:failed", data: { task: { ...task, status: "failed" }, reason: "x", failed_count: 1 } });
  expect(selectDeskViews(s, "ai")[0]!.lead!.running).toBeNull();
  expect(selectDeskViews(s, "ai")[1]!.desk.state).toBe("leaving");
});

it("late news of an earlier session changes nothing", () => {
  const s = send(start(), usage(0, "s2"));
  expect(send(s, sub("a", "working", "", "s1"))).toBe(s);
});

it("counts those who have no desk", () => {
  let s = start();
  for (let i = 0; i < SUB_DESKS + 2; i++) s = send(s, sub(`n${i}`));
  expect(selectDeskViews(s, "ai")).toHaveLength(1 + SUB_DESKS);
  expect(selectHiddenSubs(s, "ai")).toBe(2);
});

it("a screen that connects now sees who is at work", () => {
  const running = { task_id: task.id, session_id: "s1", cost_usd: 0.3, budget_usd: 2, agents: [{ agent_id: "a", name: "寫a", role: "tester", status: "working", action: "Read x" }] };
  const snap = snapshot({ pipelines: [MAIN, { ...AI, running }] });
  expect(validateEventData("snapshot", snap)).toEqual([]);
  const s = factoryReducer(ready(), { event: "snapshot", data: snap, now });
  expect(selectDeskViews(s, "ai")[1]).toMatchObject({ sub: true, agent: { display_name: "寫a", duty: "tester" }, desk: { state: "working", text: "Read x" } });
});
