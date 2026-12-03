// Replay mode has no backend: the detail panel shows what the store knows about the task.

import type { FactoryState } from "../state/reducer";
import type { HistoryItem, HistoryResponse, TaskDetailResponse, TaskRun } from "../types/api";
import type { AgentView } from "../types/events";

const ZERO = { input_tokens: 0, output_tokens: 0, cost: 0, call_count: 0 };

export function synthesizeTaskDetail(state: FactoryState, taskId: string): TaskDetailResponse | null {
  const t = state.tasks[taskId];
  if (!t) return null;
  return {
    task: {
      ...t,
      description: "",
      approval: state.awaiting[taskId]?.approval ?? "none",
      max_reworks: 3,
      created_at: "",
      updated_at: "",
      pm_output: null,
      swe_output: null,
      qa_output: null,
    },
    status_history: [],
    logs: [],
    deliverables: [],
    usage: state.usage.byTask[taskId] ?? ZERO,
    runs: syntheticRuns(state, taskId, t.status, t.rework_count),
    agent_outputs: [],
  };
}

/** The passes of execution seats the replay has seen for a task, as the one run the server would list. */
function syntheticRuns(state: FactoryState, taskId: string, status: string, reworks: number): TaskRun[] {
  const executions = state.executions[taskId] ?? [];
  if (executions.length === 0) return [];
  const main = state.pipelines[0];
  const seats = (main?.seats ?? []).flatMap((id) => {
    const a = state.agents[id];
    return a ? [{ id, display_name: a.display_name, look: a.look, kind: a.kind }] : [];
  });
  return [{
    run_no: 1, pipeline_id: main?.id ?? null, outcome: status === "done" || status === "failed" ? status : null, reason: null,
    rework_count: reworks, started_at: "", finished_at: null, cost_usd: 0, input_tokens: 0, output_tokens: 0, imported: false,
    seats, steps: [], executions,
  }];
}

/** A note from the recorded note wall (history.json) that the replay's own events never mentioned. */
export function synthesizeFromHistory(history: HistoryResponse, taskId: string): TaskDetailResponse | null {
  const item = history.items.find((i) => i.task_id === taskId);
  if (!item) return null;
  return {
    task: {
      id: item.task_id, title: item.title, priority: item.priority, status: item.status, rework_count: item.rework_count,
      description: item.reason ?? "", approval: "none", max_reworks: 3, created_at: item.started_at ?? "", updated_at: item.finished_at ?? "",
      pm_output: null, swe_output: null, qa_output: null,
    },
    status_history: [], logs: [], deliverables: [], usage: ZERO, runs: [], agent_outputs: [],
  };
}

/**
 * Replay's note wall: the recorded notes plus the tasks this replay finished itself (with their
 * passes). A recorded note with the same id gives way: ids restart in every recording, and what the
 * replay just played is what the viewer is looking at.
 */
export function withLiveTasks(recorded: HistoryResponse, state: FactoryState): HistoryResponse {
  const main = state.pipelines[0];
  const seats = (main?.seats ?? []).flatMap((id) => {
    const a = state.agents[id];
    return a ? [{ id, display_name: a.display_name, look: a.look, kind: a.kind }] : [];
  });
  const live: HistoryItem[] = [];
  for (const [id, t] of Object.entries(state.tasks)) {
    if (t.status !== "done" && t.status !== "failed") continue;
    const executions = state.executions[id] ?? [];
    live.push({
      task_id: id, title: t.title, priority: t.priority, status: t.status, pipeline_id: main?.id ?? null,
      outcome: t.status, reason: null, rework_count: t.rework_count, path: seats.map((s) => s.id), cost_usd: null,
      started_at: null, finished_at: null, deliverable_count: 0, runs: 1, stale: false,
      run_passed: executions.length > 0 ? executions[executions.length - 1]!.passed : null, seats,
    });
  }
  if (live.length === 0) return recorded;
  const liveIds = new Set(live.map((i) => i.task_id));
  const kept = recorded.items.filter((i) => !liveIds.has(i.task_id));
  const counts = { ...recorded.counts };
  for (const i of recorded.items) if (liveIds.has(i.task_id)) counts[i.status] -= 1;
  for (const i of live) counts[i.status] += 1;
  return { items: [...live, ...kept], total: kept.length + live.length, counts };
}

// The log-file agent names of the built-in stations; a custom agent's logs carry its id
// (same table as the backend's status_history_names, backend/api/tasks.py).
const BUILTIN_LOG_AGENTS: Record<string, string> = { PM_agent: "pm", SWE_agent: "swe", QA_agent: "qa" };

/** The display name for an agent name in a log file: the roster's name, else the name itself. */
export function logAgentName(agents: Record<string, AgentView>, name: string): string {
  const id = Object.hasOwn(BUILTIN_LOG_AGENTS, name) ? BUILTIN_LOG_AGENTS[name]! : name;
  return (Object.hasOwn(agents, id) && agents[id]!.display_name) || name;
}
