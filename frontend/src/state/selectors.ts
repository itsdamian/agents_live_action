// Pure selectors over FactoryState: desk views, note anchors, counters, history grouping.

import type { HistoryItem } from "../types/api";
import type { AgentView, EffectiveLlm, RunningSession, TaskStatus } from "../types/events";
import type { DeskState } from "./deskMachine";
import { defaultLineId, deskKey, lineOf, seatOf } from "./deskKey";
import type { FactoryState, Gate, NoteState } from "./reducer";
import { SUB_DESKS, agentAt, isSub } from "./sessionAgents";
import { isSessionLine } from "../lib/sessionLine";

export { DEFAULT_PIPELINE_ID } from "./deskKey";

export interface DeskView {
  /** Desk key (the seat id on the default line, "<line>/<seat>" on another, see deskKey.ts). */
  id: string;
  /** The agent sitting there. */
  seat: string;
  pipelineId: string;
  /** Undefined only while an event for an unknown agent is in flight. */
  agent: AgentView | undefined;
  desk: DeskState;
  /** Gate waiting on this desk, if any (drives `GateControls`). */
  gate: Gate | null;
  /** A subagent of a session: it comes and goes on its own. */
  sub?: true;
  /** The desk of a session line's lead; `running` while it has a task. */
  lead?: { running: RunningSession | null };
}

/** Seat ids of a pipeline in order (the default line when not named). */
export function selectSeatIds(state: FactoryState, pipelineId?: string): string[] {
  const id = pipelineId ?? defaultLineId(state.pipelines);
  return state.pipelines.find((x) => x.id === id)?.seats ?? [];
}

/** Desk keys of a pipeline in seat order (the default line when not named). */
export function selectDeskKeys(state: FactoryState, pipelineId?: string): string[] {
  const def = defaultLineId(state.pipelines);
  const id = pipelineId ?? def;
  return selectSeatIds(state, id).map((seat) => deskKey(id, seat, def));
}

/** Desks of one pipeline in seat order, with their agent and gate; the subagents at work follow their lead. */
export function selectDeskViews(state: FactoryState, pipelineId?: string): DeskView[] {
  const def = defaultLineId(state.pipelines);
  const line = pipelineId ?? def;
  const gates = Object.values(state.awaiting);
  const views: DeskView[] = [];
  const p = state.pipelines.find((x) => x.id === line);
  for (const seat of selectSeatIds(state, line)) {
    const id = deskKey(line, seat, def);
    const desk = state.desks[id];
    if (!desk) continue;
    views.push({
      id,
      seat,
      pipelineId: line,
      agent: agentAt(state, id),
      desk,
      gate: gates.find((g) => g.station === seat && (g.pipelineId ?? def) === line) ?? null,
      ...(isSessionLine(p) ? { lead: { running: p?.running ?? null } } : {}),
    });
  }
  for (const id of subDeskKeys(state, line).slice(0, SUB_DESKS)) {
    views.push({ id, seat: seatOf(id), pipelineId: line, agent: agentAt(state, id), desk: state.desks[id]!, gate: null, sub: true });
  }
  return views;
}

/** The desks of a line's subagents in the order they came, those that are just leaving included. */
function subDeskKeys(state: FactoryState, line: string): string[] {
  const def = defaultLineId(state.pipelines);
  return Object.keys(state.subs).filter((id) => state.desks[id] && isSub(seatOf(id)) && lineOf(id, def) === line);
}

/** Subagents that have no desk of their own on the screen ("還有 N 人"). */
export function selectHiddenSubs(state: FactoryState, line: string): number {
  return Math.max(0, subDeskKeys(state, line).length - SUB_DESKS);
}

/** Floors with something going on (a desk not idle), for the dots on the floor tabs. */
export function selectBusyFloors(state: FactoryState): Set<string> {
  const busy = new Set<string>();
  for (const p of state.pipelines) {
    for (const id of selectDeskKeys(state, p.id)) {
      const d = state.desks[id];
      if (d && d.state !== "idle" && d.state !== "leaving") busy.add(p.id);
    }
  }
  return busy;
}

/** Agents that are in the roster but not seated in any pipeline (the bench). */
export function selectBench(state: FactoryState): AgentView[] {
  const seated = new Set(state.pipelines.flatMap((p) => p.seats));
  return Object.values(state.agents).filter((a) => !seated.has(a.id));
}

/** The effective model of every desk, keyed by desk id. */
export function selectDeskModels(state: FactoryState): Record<string, EffectiveLlm> {
  const out: Record<string, EffectiveLlm> = {};
  for (const id of Object.keys(state.desks)) {
    const agent = state.agents[seatOf(id)];
    if (agent) out[id] = agent.effective_llm;
  }
  return out;
}

export interface ModelBadge {
  label: "Opus" | "Sonnet" | "Haiku" | "Fable" | "Mock" | "沙盒";
  /** Why a Claude choice runs as Mock; null when nothing needs explaining. */
  hint: "force_mock" | "missing_key" | null;
}

/** Badge next to the desk's name plate (D21). */
export function modelBadge(llm: EffectiveLlm): ModelBadge {
  const hint = llm.mock_reason === "force_mock" || llm.mock_reason === "missing_key" ? llm.mock_reason : null;
  if (llm.provider === "sandbox") return { label: "沙盒", hint: null };
  if (llm.provider === "mock") return { label: "Mock", hint };
  const m = llm.model.toLowerCase();
  if (m.includes("opus")) return { label: "Opus", hint };
  if (m.includes("sonnet")) return { label: "Sonnet", hint };
  if (m.includes("haiku")) return { label: "Haiku", hint };
  if (m.includes("fable")) return { label: "Fable", hint };
  return { label: "Mock", hint };
}

export interface Stats {
  completed: number;
  failed: number;
  reworks: number;
  inFlight: number;
  queue: number;
  dailyCost: number;
}

export function selectStats(state: FactoryState): Stats {
  const inFlight = Object.values(state.tasks).filter(
    (t) => t.status === "in_progress" || t.status === "awaiting_approval",
  ).length;
  // Done/failed come from history_counts (§6.3a point 7) so the stats bar, the outbox tray and the
  // note wall show the same numbers.
  return {
    completed: state.historyCounts.done,
    failed: state.historyCounts.failed,
    reworks: state.counters.reworks,
    inFlight,
    queue: state.queueSize,
    dailyCost: state.usage.dailyCost,
  };
}

/** Done and failed tasks of one line: each task counts on the line it ran on last. */
export function selectLineCounts(state: FactoryState, pipelineId: string): { done: number; failed: number } {
  const def = defaultLineId(state.pipelines);
  const counts = { done: 0, failed: 0 };
  for (const t of Object.values(state.tasks)) {
    if ((t.status === "done" || t.status === "failed") && (state.taskLines[t.id] ?? def) === pipelineId) counts[t.status] += 1;
  }
  return counts;
}

/** A tray is named with its floor when the note knows it (each floor has its own trays). */
export type NoteAnchor =
  | { kind: "inbox"; floor?: string }
  | { kind: "outbox"; floor?: string }
  | { kind: "desk"; id: string };

/** Where a note should sit (the target of its next flight). */
export function noteAnchor(note: NoteState): NoteAnchor {
  const floor = note.pipelineId ? { floor: note.pipelineId } : {};
  if (note.at === "inbox") return { kind: "inbox", ...floor };
  if (note.at === "outbox") return { kind: "outbox", ...floor };
  return { kind: "desk", id: note.at };
}

/** Notes to draw: in-flight ones first, then finished ones that are still on the outbox. */
export function selectNotes(state: FactoryState): NoteState[] {
  return Object.values(state.notes);
}

export function selectGates(state: FactoryState): Gate[] {
  return Object.values(state.awaiting);
}

export function selectUnseenAlerts(state: FactoryState): number {
  return Math.max(0, state.alerts.length - state.alertsSeen);
}

export function selectHasCritical(state: FactoryState): boolean {
  return state.alerts.slice(state.alertsSeen).some((a) => a.level === "critical");
}

// ---- history grouping ------------------------------------------------------

export const STATUS_ORDER: readonly TaskStatus[] = ["in_progress", "awaiting_approval", "pending", "done", "failed"];

export interface HistoryGroup {
  key: string;
  items: HistoryItem[];
}

/** Group note-wall items by pipeline (first-seen order) or by status (STATUS_ORDER). */
export function groupHistory(items: HistoryItem[], by: "pipeline" | "status"): HistoryGroup[] {
  const groups = new Map<string, HistoryItem[]>();
  for (const item of items) {
    const key = by === "status" ? item.status : (item.pipeline_id ?? "main");
    const list = groups.get(key);
    if (list) list.push(item);
    else groups.set(key, [item]);
  }
  const keys = [...groups.keys()];
  if (by === "status") {
    keys.sort((a, b) => STATUS_ORDER.indexOf(a as TaskStatus) - STATUS_ORDER.indexOf(b as TaskStatus));
  }
  return keys.map((key) => ({ key, items: groups.get(key) ?? [] }));
}

/** The task that is running now (or waiting at a gate), if any: the one to open from the stats bar. */
/**
 * The task a line is busy with (waiting at its gate, or in progress on it), or null. A lineup change
 * on that line waits for it; another line's task does not count (plan 10.2: lines run apart).
 */
export function selectLineTaskId(state: FactoryState, pipelineId: string): string | null {
  if (state.pipelines.length < 2) return selectCurrentTaskId(state);
  const def = defaultLineId(state.pipelines);
  const gate = Object.values(state.awaiting).find((g) => (g.pipelineId ?? def) === pipelineId);
  if (gate) return gate.taskId;
  const note = Object.values(state.notes).find(
    (n) => n.pipelineId === pipelineId && state.tasks[n.taskId]?.status === "in_progress",
  );
  return note ? note.taskId : null;
}

export function selectCurrentTaskId(state: FactoryState): string | null {
  const gate = Object.values(state.awaiting)[0];
  if (gate) return gate.taskId;
  const running = Object.values(state.tasks).find((t) => t.status === "in_progress");
  return running ? running.id : null;
}
