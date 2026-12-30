// factoryReducer (plan D12, §11.2): a pure function of (state, action).
// Actions are server events (stamped with `now` by the caller, since the reducer never reads a
// clock) plus a few UI actions. The state is rebuilt from scratch by every `snapshot`.
//
// Ported from the old frontend/js/state.js: task normalisation, counters, snapshot rebuild.
// Events on the live channel (agent:phase, agent:joined/left, pipeline:*, llm:updated) and the
// pipeline channel have no ordering guarantee between them (E4), so every case tolerates
// arriving early or late.

import type { RunExecution } from "../types/api";
import type {
  AgentView,
  DevOpsAlertData,
  HistoryCounts,
  LlmChoice,
  LlmInfo,
  RunnerStatus,
  PipelineView,
  StationSnapshot,
  ServerEvent,
  Snapshot,
  TaskSummary,
  UsageSummary,
} from "../types/events";
import { deskStep, isGone, newDesk, type DeskInput, type DeskState } from "./deskMachine";
import { defaultLineId, deskKey, lineOf, seatOf as seatOfKey } from "./deskKey";
import { subKeys, subSeat, subsOf, withAgent, withUsage, type SubAgent } from "./sessionAgents";
import { pruneRecent, pushRecent, recentFromEvent, type RecentByDesk } from "./recent";

// ---- state -----------------------------------------------------------------

export type ConnectionStatus = "connecting" | "open" | "reconnecting" | "closed" | "error";

export interface ConnectionState {
  status: ConnectionStatus;
  attempt: number;
  delay: number | null;
  reason: string | null;
}

export type NoteAt = "inbox" | "outbox" | string;

/** The paper note of one in-flight (or just finished) task. `at` is a desk id, "inbox" or "outbox". */
export interface NoteState {
  taskId: string;
  title: string;
  /** The floor the note is on (its task's line); inbox / outbox are that floor's trays. */
  pipelineId: string;
  /** "inbox", "outbox" or a desk key (see deskKey.ts). */
  at: NoteAt;
  tone: "normal" | "bad" | "ok";
  reworks: number;
  /** Set when the task failed (note lands in the outbox, red). */
  failed: boolean;
}

export interface Gate {
  taskId: string;
  title: string;
  /** The line of the gate's desk (several lines, plan 10.1). */
  pipelineId: string;
  station: string;
  approval: "none" | "after_swe" | "after_qa";
}

export interface Counters {
  created: number;
  completed: number;
  failed: number;
  reworks: number;
}

export interface UsageState {
  project: UsageSummary;
  dailyCost: number;
  dailyBudgetUsd: number | null;
  projectBudgetUsd: number | null;
  budgetPaused: boolean;
  byTask: Record<string, UsageSummary>;
}

export interface PendingPipeline {
  seats: string[];
  reason: string;
  taskId: string;
}

export interface AlertEntry extends DevOpsAlertData {
  id: number;
}

export interface FactoryState {
  projectId: string | null;
  connection: ConnectionState;
  /** True once a snapshot has been applied. */
  ready: boolean;
  /**
   * How many snapshots have been applied (each connect and reconnect sends one). Lets views tell a
   * rebuilt state from live changes, e.g. LiveAnnouncer does not read a reconnect as news.
   */
  snapshotCount: number;
  mockMode: boolean;
  forceMock: boolean;
  engine: string | null;
  taskStore: "file" | "db" | null;
  llm: LlmInfo | null;
  /** Whether this server can run execution seats; null for a recording that predates them. */
  runner: RunnerStatus | null;
  agents: Record<string, AgentView>;
  pipelines: PipelineView[];
  pendingPipelines: Record<string, PendingPipeline>;
  tasks: Record<string, TaskSummary>;
  /** Line each task ran on last, by task id; a task not in it belongs to the default line. */
  taskLines: Record<string, string>;
  desks: Record<string, DeskState>;
  /** Subagents of the session lines, by desk key, as long as their desk is there. */
  subs: Record<string, SubAgent>;
  notes: Record<string, NoteState>;
  awaiting: Record<string, Gate>;
  counters: Counters;
  queueSize: number;
  usage: UsageState;
  historyCounts: HistoryCounts;
  /** How many to-do tasks were cancelled (lists fetched over REST reload when it changes). */
  cancelled: number;
  alerts: AlertEntry[];
  /** Number of alerts the user has already seen (drives the DevOps red dot). */
  alertsSeen: number;
  alertSeq: number;
  /** Last actions of each desk (by desk key), newest first (plan §11.7 desk card). */
  recent: RecentByDesk;
  /** Passes of execution seats seen since the snapshot, by task id (replay has no task detail to ask). */
  executions: Record<string, RunExecution[]>;
}

const MAX_ALERTS = 50;

const zeroUsage = (): UsageSummary => ({ input_tokens: 0, output_tokens: 0, cost: 0, call_count: 0 });
const zeroCounts = (): HistoryCounts => ({ pending: 0, in_progress: 0, awaiting_approval: 0, done: 0, failed: 0 });

export function initialState(projectId: string | null = null): FactoryState {
  return {
    projectId,
    connection: { status: "connecting", attempt: 0, delay: null, reason: null },
    ready: false,
    snapshotCount: 0,
    mockMode: false,
    forceMock: false,
    engine: null,
    taskStore: null,
    llm: null,
    runner: null,
    agents: {},
    pipelines: [],
    pendingPipelines: {},
    tasks: {},
    taskLines: {},
    desks: {},
    subs: {},
    notes: {},
    awaiting: {},
    counters: { created: 0, completed: 0, failed: 0, reworks: 0 },
    queueSize: 0,
    usage: {
      project: zeroUsage(),
      dailyCost: 0,
      dailyBudgetUsd: null,
      projectBudgetUsd: null,
      budgetPaused: false,
      byTask: {},
    },
    historyCounts: zeroCounts(),
    cancelled: 0,
    alerts: [],
    alertsSeen: 0,
    alertSeq: 0,
    recent: {},
    executions: {},
  };
}

// ---- actions ---------------------------------------------------------------

/** A server event stamped with the caller's clock. */
export type ServerAction = ServerEvent & { now: number };

export type UiAction =
  | { type: "reset"; projectId: string | null }
  | { type: "connection"; status: ConnectionStatus; attempt?: number; delay?: number | null; reason?: string | null }
  | { type: "tick"; now: number }
  | { type: "alerts_seen" }
  /** Replace the roster after `GET /agents` (also lists agents that sit on the bench). */
  | { type: "agents_loaded"; agents: AgentView[]; pipelines: PipelineView[]; now: number }
  /** `counts` of an unfiltered-by-pipeline `GET /history` (plan §6.3a point 7: the wall corrects them). */
  | { type: "history_counts"; counts: HistoryCounts };

export type FactoryAction = ServerAction | UiAction;

// ---- helpers ---------------------------------------------------------------

type TaskLike = Pick<TaskSummary, "id" | "title" | "priority" | "rework_count" | "status">;

function toSummary(t: TaskLike, status: TaskSummary["status"]): TaskSummary {
  return { id: t.id, title: t.title, priority: t.priority, status, rework_count: t.rework_count };
}

/** Upsert a task from an event; `status` is the lifecycle status the event implies. */
function upsertTask(state: FactoryState, t: TaskLike, status: TaskSummary["status"]): FactoryState {
  const prev = state.tasks[t.id];
  let counts = state.historyCounts;
  if (prev && prev.status !== status) counts = shiftCount(counts, prev.status, status);
  else if (!prev) counts = { ...counts, [status]: counts[status] + 1 };
  return {
    ...state,
    tasks: { ...state.tasks, [t.id]: toSummary(t, status) },
    historyCounts: counts,
  };
}

function shiftCount(c: HistoryCounts, from: TaskSummary["status"], to: TaskSummary["status"]): HistoryCounts {
  if (from === to) return c;
  return { ...c, [from]: Math.max(0, c[from] - 1), [to]: c[to] + 1 };
}

function setDesk(state: FactoryState, id: string, input: DeskInput, now: number): FactoryState {
  const desk = state.desks[id];
  if (!desk) return state;
  const next = deskStep(desk, input, now);
  return next === desk ? state : { ...state, desks: { ...state.desks, [id]: next } };
}

function mapDesks(state: FactoryState, input: DeskInput, now: number, only?: Set<string>): FactoryState {
  let changed = false;
  const desks: Record<string, DeskState> = {};
  for (const [id, desk] of Object.entries(state.desks)) {
    const next = only && !only.has(id) ? desk : deskStep(desk, input, now);
    if (next !== desk) changed = true;
    desks[id] = next;
  }
  return changed ? { ...state, desks } : state;
}

/** The desk keys of one floor. */
function floorKeys(state: FactoryState, pipelineId: string): Set<string> {
  const def = defaultLineId(state.pipelines);
  const keys = new Set<string>();
  for (const id of Object.keys(state.desks)) if (lineOf(id, def) === pipelineId) keys.add(id);
  return keys;
}

function setNote(state: FactoryState, taskId: string, patch: Partial<NoteState>, base?: NoteState): FactoryState {
  const prev = state.notes[taskId] ?? base;
  if (!prev) return state;
  return { ...state, notes: { ...state.notes, [taskId]: { ...prev, ...patch } } };
}

/** The desk key of every seat of every line (a desk per line and seat, plan 10.2a E-e), and of the subagents
    at work. */
function allDeskKeys(pipelines: PipelineView[]): string[] {
  const def = defaultLineId(pipelines);
  const seen = new Set<string>();
  for (const p of pipelines) for (const id of p.seats) seen.add(deskKey(p.id, id, def));
  for (const key of subKeys(pipelines)) seen.add(key);
  return [...seen];
}

/** The line an event belongs to: the envelope's, else the default one (a recording from before). */
function lineOfEvent(state: FactoryState, action: ServerAction): string {
  return action.pipeline_id ?? defaultLineId(state.pipelines);
}

/** The desk key of `seat` on the event's line. */
function keyFor(state: FactoryState, action: ServerAction, seat: string): string {
  return deskKey(lineOfEvent(state, action), seat, defaultLineId(state.pipelines));
}

/** Make sure every seated agent has a desk; desks for seats that left are set to `leaving`. */
function syncDesks(state: FactoryState, now: number): FactoryState {
  const seated = new Set(allDeskKeys(state.pipelines));
  const desks = { ...state.desks };
  for (const id of seated) if (!desks[id]) desks[id] = newDesk(id, now);
  for (const [id, desk] of Object.entries(desks)) {
    if (!seated.has(id) && desk.state !== "leaving") desks[id] = deskStep(desk, { type: "leave" }, now);
  }
  return { ...state, ...markPendingExit({ ...state, desks }) };
}

/** Flag desks whose seat is not in the pending lineup ("這張做完就離開"). */
function markPendingExit(state: FactoryState): Pick<FactoryState, "desks"> {
  const def = defaultLineId(state.pipelines);
  const desks: Record<string, DeskState> = {};
  for (const [id, desk] of Object.entries(state.desks)) {
    let exiting = false;
    for (const p of state.pipelines) {
      const pending = state.pendingPipelines[p.id];
      const seat = p.seats.find((s) => deskKey(p.id, s, def) === id);
      if (pending && seat !== undefined && !pending.seats.includes(seat)) exiting = true;
    }
    desks[id] = desk.pendingExit === exiting ? desk : { ...desk, pendingExit: exiting };
  }
  return { desks };
}

function mergeAgents(prev: Record<string, AgentView>, list: AgentView[]): Record<string, AgentView> {
  const next = { ...prev };
  for (const a of list) next[a.id] = a;
  return next;
}

function noteFor(taskId: string, title: string, at: NoteAt, reworks: number, pipelineId: string): NoteState {
  return { taskId, title, pipelineId, at, tone: "normal", reworks, failed: false };
}

// ---- snapshot --------------------------------------------------------------

function applySnapshot(prev: FactoryState, snap: Snapshot, now: number): FactoryState {
  const base = initialState(prev.projectId);
  let state: FactoryState = {
    ...base,
    projectId: snap.pipeline.project_id || prev.projectId,
    connection: prev.connection,
    ready: true,
    snapshotCount: prev.snapshotCount + 1,
    mockMode: snap.mock_mode,
    forceMock: snap.force_mock,
    engine: snap.engine,
    taskStore: snap.task_store,
    llm: snap.llm,
    runner: snap.runner ?? null,
    agents: mergeAgents({}, snap.agents),
    pipelines: snap.pipelines.map((p) => ({ ...p })),
    queueSize: snap.pipeline.queue_size,
    counters: {
      created: 0,
      completed: snap.pipeline.done_count,
      failed: snap.pipeline.failed_count,
      reworks: snap.tasks.reduce((n, t) => n + t.rework_count, 0),
    },
    usage: {
      project: snap.usage.project,
      dailyCost: snap.usage.daily_cost,
      dailyBudgetUsd: snap.usage.daily_budget_usd,
      projectBudgetUsd: snap.usage.project_budget_usd,
      budgetPaused: snap.usage.budget_paused,
      byTask: {},
    },
    historyCounts: snap.history_counts,
    taskLines: { ...snap.task_lines },
    alertSeq: 0,
  };

  const tasks: Record<string, TaskSummary> = {};
  for (const t of snap.tasks) tasks[t.id] = toSummary(t, t.status);
  state.tasks = tasks;

  // Alerts replayed from the snapshot count as already seen.
  state.alerts = snap.devops_alerts.slice(-MAX_ALERTS).map((a, i) => ({ ...a, id: i + 1 }));
  state.alertSeq = state.alerts.length;
  state.alertsSeen = state.alerts.length;

  // Desks: every seat of every line, plus stations the backend reports for the default line.
  const def = defaultLineId(state.pipelines);
  const desks: Record<string, DeskState> = {};
  for (const id of allDeskKeys(state.pipelines)) desks[id] = newDesk(id, now);
  for (const id of Object.keys(snap.pipeline.stations)) if (!desks[id]) desks[id] = newDesk(id, now);
  state.desks = desks;
  state.subs = subsOf(state.pipelines);
  for (const p of state.pipelines) {
    for (const a of p.running?.agents ?? []) {
      state = setDesk(state, deskKey(p.id, subSeat(a.agent_id), def), { type: "phase", taskId: p.running!.task_id, phase: "thinking", text: a.action || "開始了…" }, now);
    }
  }

  // Each line's stations: `pipelines[].stations` (Task 42), else `pipeline.stations` for the default line.
  const stationsByLine: [string, Record<string, StationSnapshot>][] = [[def, snap.pipeline.stations]];
  for (const p of snap.pipelines) if (p.id !== def && p.stations) stationsByLine.push([p.id, p.stations]);

  // Station occupancy → desk state and the notes in flight.
  const notes: Record<string, NoteState> = {};
  const gateLine: Record<string, string> = {};
  for (const [line, stations] of stationsByLine) {
    for (const [seat, st] of Object.entries(stations)) {
      if (!st.task_id) continue;
      const id = deskKey(line, seat, def);
      const title = st.task_title ?? state.tasks[st.task_id]?.title ?? st.task_id;
      const reworks = state.tasks[st.task_id]?.rework_count ?? 0;
      if (st.status === "working") {
        state = setDesk(state, id, { type: "working", taskId: st.task_id }, now);
        notes[st.task_id] = noteFor(st.task_id, title, id, reworks, line);
      } else if (st.status === "awaiting_approval") {
        state = setDesk(state, id, { type: "awaiting", taskId: st.task_id }, now);
        notes[st.task_id] = noteFor(st.task_id, title, id, reworks, line);
        gateLine[st.task_id] = line;
      }
    }
  }

  // Gates (E5: rebuilt from the snapshot, never re-emitted after a restart). The line of a gate is
  // the one whose station shows it waiting; the default line otherwise.
  const awaiting: Record<string, Gate> = {};
  for (const g of snap.pipeline.awaiting_approval) {
    const line = gateLine[g.task.id] ?? def;
    awaiting[g.task.id] = { taskId: g.task.id, title: g.task.title, pipelineId: line, station: g.station, approval: g.approval };
    state.tasks[g.task.id] = toSummary(g.task, "awaiting_approval");
  }
  state.awaiting = awaiting;
  for (const g of Object.values(awaiting)) {
    if (!notes[g.taskId]) {
      const id = deskKey(g.pipelineId, g.station, def);
      notes[g.taskId] = noteFor(g.taskId, g.title, id, state.tasks[g.taskId]?.rework_count ?? 0, g.pipelineId);
      state = setDesk(state, id, { type: "awaiting", taskId: g.taskId }, now);
    }
  }
  state.notes = notes;

  // Recent desk actions are client-side history: a reconnect to the same project keeps them.
  if (state.projectId === prev.projectId) state.recent = pruneRecent(prev.recent, Object.keys(state.desks));

  // Bubble text of in-flight phases (keyed by station: the desk of that seat working on that task).
  for (const [seat, live] of Object.entries(snap.live)) {
    const id = Object.keys(state.desks).find((k) => seatOfKey(k) === seat && state.desks[k]!.taskId === live.task_id) ?? seat;
    const desk = state.desks[id];
    if (desk && desk.state === "working") {
      state = {
        ...state,
        desks: { ...state.desks, [id]: { ...desk, phase: live.phase, text: live.text } },
      };
    }
  }
  return state;
}

// ---- reducer ---------------------------------------------------------------

export function factoryReducer(state: FactoryState, action: FactoryAction): FactoryState {
  if (!("event" in action)) return reduceUi(state, action);
  return reduceServer(state, action);
}

function reduceUi(state: FactoryState, action: UiAction): FactoryState {
  switch (action.type) {
    case "reset":
      return initialState(action.projectId);
    case "connection":
      return {
        ...state,
        connection: {
          status: action.status,
          attempt: action.attempt ?? (action.status === "reconnecting" ? state.connection.attempt : 0),
          delay: action.delay ?? null,
          reason: action.reason ?? null,
        },
      };
    case "history_counts":
      return { ...state, historyCounts: { ...action.counts } };
    case "alerts_seen":
      return state.alertsSeen === state.alerts.length ? state : { ...state, alertsSeen: state.alerts.length };
    case "agents_loaded": {
      const next: FactoryState = {
        ...state,
        agents: mergeAgents({}, action.agents),
        pipelines: action.pipelines.map((p) => ({ ...p })),
      };
      return syncDesks(next, action.now);
    }
    case "tick": {
      const now = action.now;
      let changed = false;
      const desks: Record<string, DeskState> = {};
      for (const [id, desk] of Object.entries(state.desks)) {
        if (isGone(desk, now)) {
          changed = true;
          continue;
        }
        let next = deskStep(desk, { type: "tick" }, now);
        // A subagent has said hello and is at work, although it has not named an action yet.
        if (next.state === "idle" && state.subs[id]) next = deskStep(next, { type: "phase", taskId: runningOn(state, id), phase: "thinking", text: "想想怎麼做…" }, now);
        if (next !== desk) changed = true;
        desks[id] = next;
      }
      if (!changed) return state;
      const subs = Object.fromEntries(Object.entries(state.subs).filter(([id]) => id in desks));
      return { ...state, desks, subs, recent: pruneRecent(state.recent, Object.keys(desks)) };
    }
  }
}

function reduceServer(state: FactoryState, action: ServerAction): FactoryState {
  const next = reduceEvent(state, action);
  const found = recentFromEvent(action, action.now);
  const hit = found && { ...found, desk: keyFor(next, action, found.desk) };
  if (!hit || !(hit.desk in next.desks)) return next;
  const task = next.tasks[hit.action.taskId];
  const entry = {
    ...hit.action,
    title: hit.action.title || task?.title || hit.action.taskId,
    reworks: hit.action.title ? hit.action.reworks : (task?.rework_count ?? 0),
  };
  return { ...next, recent: pushRecent(next.recent, hit.desk, entry) };
}

function reduceEvent(state: FactoryState, action: ServerAction): FactoryState {
  const now = action.now;
  switch (action.event) {
    case "snapshot":
      return applySnapshot(state, action.data, now);

    case "task:created": {
      const { task, queue_size } = action.data;
      let s = upsertTask(state, task, "in_progress");
      const line = lineOfEvent(state, action);
      // Finished notes from earlier tasks on this floor are no longer needed. Another floor's stay:
      // the lines run at once (F17), and its note may still be resting in its outbox.
      const notes: Record<string, NoteState> = {};
      for (const [id, n] of Object.entries(s.notes)) if (n.at !== "outbox" || n.pipelineId !== line) notes[id] = n;
      notes[task.id] = noteFor(task.id, task.title, "inbox", task.rework_count, line);
      s = {
        ...s,
        notes,
        taskLines: { ...s.taskLines, [task.id]: line },
        queueSize: queue_size,
        counters: { ...s.counters, created: s.counters.created + 1 },
      };
      return s;
    }

    case "task:cancelled": {
      const { task_id, task, queue_size, history_counts } = action.data;
      const tasks = { ...state.tasks };
      const notes = { ...state.notes };
      delete tasks[task_id];
      delete notes[task_id];
      if (task) tasks[task_id] = toSummary(task, task.status);
      return {
        ...state, tasks, notes, queueSize: queue_size, historyCounts: history_counts,
        counters: { ...state.counters, completed: history_counts.done, failed: history_counts.failed },
        cancelled: state.cancelled + 1,
      };
    }

    case "station:update": {
      const d = action.data;
      const id = keyFor(state, action, d.station);
      const line = lineOfEvent(state, action);
      if (d.status === "working") {
        let s = upsertTask(state, d.task, "in_progress");
        s = setDesk(s, id, { type: "working", taskId: d.task.id }, now);
        return setNote(s, d.task.id, { at: id, tone: "normal", reworks: d.task.rework_count, pipelineId: line },
          noteFor(d.task.id, d.task.title, id, d.task.rework_count, line));
      }
      if (d.status === "rework") {
        let s = upsertTask(state, d.task, "in_progress");
        s = setDesk(s, id, { type: "rework", taskId: d.task.id }, now);
        s = { ...s, counters: { ...s.counters, reworks: s.counters.reworks + 1 } };
        return setNote(s, d.task.id, { at: id, tone: "bad", reworks: d.task.rework_count, pipelineId: line },
          noteFor(d.task.id, d.task.title, id, d.task.rework_count, line));
      }
      // done | error
      const s = upsertTask(state, d.task, state.tasks[d.task.id]?.status ?? "in_progress");
      return setDesk(s, id, { type: "done", taskId: d.task.id }, now);
    }

    case "task:completed": {
      const { task, done_count } = action.data;
      let s = upsertTask(state, task, "done");
      s = { ...s, counters: { ...s.counters, completed: done_count } };
      s = setNote(s, task.id, { at: "outbox", tone: "ok", reworks: task.rework_count, failed: false },
        noteFor(task.id, task.title, "outbox", task.rework_count, lineOfEvent(state, action)));
      s = endSession(removeGate(s, task.id), task.id, now);
      // The idle desks of the task's floor cheer.
      return mapDesks(s, { type: "completed" }, now, floorKeys(s, lineOfEvent(state, action)));
    }

    case "task:failed": {
      const { task, failed_count } = action.data;
      let s = upsertTask(state, task, "failed");
      s = { ...s, counters: { ...s.counters, failed: failed_count } };
      s = setNote(s, task.id, { at: "outbox", tone: "bad", reworks: task.rework_count, failed: true },
        noteFor(task.id, task.title, "outbox", task.rework_count, lineOfEvent(state, action)));
      s = endSession(removeGate(s, task.id), task.id, now);
      return mapDesks(s, { type: "task_ended", taskId: task.id }, now);
    }

    case "task:awaiting_approval": {
      const { task, station, approval } = action.data;
      const line = lineOfEvent(state, action);
      const id = keyFor(state, action, station);
      let s = upsertTask(state, task, "awaiting_approval");
      s = {
        ...s,
        awaiting: { ...s.awaiting, [task.id]: { taskId: task.id, title: task.title, pipelineId: line, station, approval } },
      };
      s = setNote(s, task.id, { at: id }, noteFor(task.id, task.title, id, task.rework_count, line));
      return setDesk(s, id, { type: "awaiting", taskId: task.id }, now);
    }

    case "task:approved":
    case "task:rejected": {
      const { task, station } = action.data;
      let s = upsertTask(state, task, "in_progress");
      s = removeGate(s, task.id);
      return setDesk(s, keyFor(state, action, station), { type: "gate_resolved" }, now);
    }

    case "usage:update": {
      const d = action.data;
      return {
        ...state,
        usage: {
          ...state.usage,
          project: d.project_usage,
          dailyCost: d.daily_cost,
          byTask: { ...state.usage.byTask, [d.task_id]: d.task_usage },
        },
      };
    }

    case "devops:alert": {
      const id = state.alertSeq + 1;
      const alerts = [...state.alerts, { ...action.data, id }].slice(-MAX_ALERTS);
      return { ...state, alerts, alertSeq: id };
    }

    case "agent:phase": {
      const d = action.data;
      return setDesk(state, keyFor(state, action, d.station), { type: "phase", taskId: d.task_id, phase: d.phase, text: d.text, last: d.step >= d.of }, now);
    }

    case "run:executed": {
      // Live mode reads the report from the task detail; replay has no server, so the passes are kept
      // here for the synthesized detail and note wall. (They are never shown to the desks.)
      const d = action.data;
      const entry: RunExecution = {
        station: d.station, seq: d.attempt, passed: d.passed, commands: d.commands, report_path: d.report_path, report_url: null, at: "",
      };
      const list = (state.executions[d.task_id] ?? []).filter((e) => !(e.station === d.station && e.seq === d.attempt));
      return { ...state, executions: { ...state.executions, [d.task_id]: [...list, entry] } };
    }

    case "agent:token":
      // Stage 2: tokens go to the liveText store, not the reducer.
      return state;

    case "agent:joined": {
      const { agent, pipeline_id, position } = action.data;
      const agents = { ...state.agents, [agent.id]: agent };
      let pipelines = state.pipelines;
      const target = pipelines.find((p) => p.id === pipeline_id);
      if (target && !target.seats.includes(agent.id)) {
        const seats = [...target.seats];
        seats.splice(Math.min(Math.max(position, 0), seats.length), 0, agent.id);
        pipelines = pipelines.map((p) => (p.id === pipeline_id ? { ...p, seats } : p));
      }
      let s: FactoryState = { ...state, agents, pipelines };
      s = syncDesks(s, now);
      return setDesk(s, deskKey(pipeline_id, agent.id, defaultLineId(s.pipelines)), { type: "joined" }, now);
    }

    case "agent:left": {
      const { agent_id, pipeline_id } = action.data;
      const pipelines = state.pipelines.map((p) =>
        p.id === pipeline_id ? { ...p, seats: p.seats.filter((id) => id !== agent_id) } : p,
      );
      const s: FactoryState = { ...state, pipelines };
      return syncDesks(s, now);
    }

    case "pipeline:updated": {
      const { pipeline, agents } = action.data;
      const prevView = state.pipelines.find((p) => p.id === pipeline.id);
      // With several lines the event names the line's rule and whether it is the default (Task 43b);
      // a project with one line sends neither: a new line is then never the default one, and an
      // existing one keeps what it was.
      const view: PipelineView = {
        is_default:
          pipeline.is_default !== undefined
            ? pipeline.is_default
            : prevView
              ? prevView.is_default
              : state.pipelines.length === 0 || undefined,
        route: pipeline.route !== undefined ? pipeline.route : (prevView?.route ?? null),
        id: pipeline.id,
        name: pipeline.name,
        seats: [...pipeline.seats],
        pending_seats: null,
        // Only a session line sends its mode.
        ...(pipeline.mode === "session" ? { mode: pipeline.mode, session: pipeline.session, running: prevView?.running ?? null } : {}),
      };
      if (view.is_default === undefined) delete view.is_default;
      const pipelines = prevView
        ? state.pipelines.map((p) => (p.id === pipeline.id ? view : p))
        : [...state.pipelines, view];
      const pending = { ...state.pendingPipelines };
      delete pending[pipeline.id];
      const s: FactoryState = {
        ...state,
        pipelines,
        pendingPipelines: pending,
        agents: mergeAgents({}, agents),
      };
      return syncDesks(s, now);
    }

    case "pipeline:pending": {
      const d = action.data;
      const s: FactoryState = {
        ...state,
        pendingPipelines: {
          ...state.pendingPipelines,
          [d.pipeline_id]: { seats: [...d.seats], reason: d.reason, taskId: d.task_id },
        },
        pipelines: state.pipelines.map((p) => (p.id === d.pipeline_id ? { ...p, pending_seats: [...d.seats] } : p)),
      };
      return { ...s, ...markPendingExit(s) };
    }

    case "pipeline:removed": {
      const { pipeline_id } = action.data;
      if (!state.pipelines.some((p) => p.id === pipeline_id)) return state;
      const pending = { ...state.pendingPipelines };
      delete pending[pipeline_id];
      const s: FactoryState = {
        ...state,
        pipelines: state.pipelines.filter((p) => p.id !== pipeline_id),
        pendingPipelines: pending,
      };
      return syncDesks(s, now);
    }

    case "session:usage": {
      const line = lineOfEvent(state, action);
      const pipelines = state.pipelines.map((p) => (p.id === line ? { ...p, running: withUsage(p.running, action.data) } : p));
      return syncDesks({ ...state, pipelines }, now);
    }

    case "session:agent": {
      const d = action.data;
      const line = lineOfEvent(state, action);
      const p = state.pipelines.find((x) => x.id === line);
      if (p?.running?.session_id !== d.session_id) return state;
      const key = keyFor(state, action, subSeat(d.agent_id));
      const isNew = !p.running.agents.some((a) => a.agent_id === d.agent_id);
      const pipelines = state.pipelines.map((x) => (x === p ? { ...x, running: withAgent(p.running!, d) } : x));
      if (d.status !== "working") return syncDesks({ ...state, pipelines }, now);
      const s = syncDesks({ ...state, pipelines, subs: { ...state.subs, [key]: { name: d.name, role: d.role } } }, now);
      if (d.action) return setDesk(s, key, { type: "phase", taskId: d.task_id, phase: "thinking", text: d.action }, now);
      return isNew ? setDesk(s, key, { type: "joined" }, now) : s;
    }

    case "llm:updated": {
      const d = action.data;
      const project: LlmChoice = d.project_llm;
      return {
        ...state,
        agents: mergeAgents({}, d.agents),
        llm: state.llm ? { ...state.llm, project } : state.llm,
      };
    }
  }
}

/** The task of the session at a desk. */
function runningOn(state: FactoryState, key: string): string {
  const line = lineOf(key, defaultLineId(state.pipelines));
  return state.pipelines.find((p) => p.id === line)?.running?.task_id ?? "";
}

/** The task is over: its session has nobody at work any more. */
function endSession(state: FactoryState, taskId: string, now: number): FactoryState {
  if (!state.pipelines.some((p) => p.running?.task_id === taskId)) return state;
  return syncDesks({ ...state, pipelines: state.pipelines.map((p) => (p.running?.task_id === taskId ? { ...p, running: null } : p)) }, now);
}

function removeGate(state: FactoryState, taskId: string): FactoryState {
  if (!(taskId in state.awaiting)) return state;
  const awaiting = { ...state.awaiting };
  delete awaiting[taskId];
  return { ...state, awaiting };
}
