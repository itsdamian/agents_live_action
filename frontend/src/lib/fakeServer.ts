// Replay mode has no backend: UI actions that would call the API produce the events the
// server would have broadcast instead (same approach as the approval gate in GateControls).

import type { FactoryState } from "../state/reducer";
import { defaultLineId } from "../state/deskKey";
import type { Effective, NewPipelineRequest, PutPipelineRequest } from "../types/api";
import type { AgentKind, AgentView, EffectiveLlm, LlmChoice, Look, PipelineView, ServerEvent } from "../types/events";
import { ApiRequestError } from "../net/api";
import { deriveAgentId, insertSeat, LIMITS } from "./validation";
import { resolveLlmLocal } from "./llmChoice";

export const MAIN_PIPELINE = "main";

/** The line a fake change is about: the one named, else the default line. */
const lineId = (state: FactoryState, pipelineId?: string): string => pipelineId ?? defaultLineId(state.pipelines);

const seatsOf = (state: FactoryState, pipelineId: string): string[] =>
  state.pipelines.find((p) => p.id === pipelineId)?.seats ?? [];

/** What an execution seat shows as its "model" in replay (mirror of the server's `sandbox_effective_llm`). */
const REPLAY_SANDBOX: EffectiveLlm = { provider: "sandbox", model: "golang:1.27-bookworm", source: "execution", mock_reason: null };

const roster = (state: FactoryState): AgentView[] => Object.values(state.agents);

function llmEnv(state: FactoryState) {
  return { forceMock: state.forceMock, keyPresent: state.llm?.anthropic_key_present ?? false };
}

function project(state: FactoryState): LlmChoice {
  return state.llm?.project ?? "mock";
}

function pipelineEvent(
  state: FactoryState,
  seats: string[],
  agents: AgentView[],
  pipelineId: string = lineId(state),
  change: Pick<PutPipelineRequest, "name" | "route"> = {},
): ServerEvent {
  const p = state.pipelines.find((x) => x.id === pipelineId);
  // Like the server (Task 43b): with several lines the event names the line's rule and default.
  const lines = new Set([...state.pipelines.map((x) => x.id), pipelineId]).size;
  const meta =
    lines >= 2
      ? {
          route: change.route !== undefined ? change.route : (p?.route ?? null),
          is_default: pipelineId === defaultLineId(state.pipelines),
        }
      : {};
  return {
    event: "pipeline:updated",
    pipeline_id: pipelineId,
    data: { pipeline: { id: pipelineId, name: change.name ?? p?.name ?? "主線", seats, ...meta }, agents },
  };
}

export interface NewAgentInput {
  displayName: string;
  duty: string;
  kind: AgentKind;
  look: Look;
  llm: LlmChoice | null;
  /** Seat the agent sits behind; null = first. */
  after: string | null;
}

/**
 * `POST /agents` while idle: the agent is created and seated at once. Like the server, an
 * `after` that is not on the line is refused with 422 (thrown as `ApiRequestError`).
 */
export function fakeCreateAgent(
  state: FactoryState,
  input: NewAgentInput,
  pipelineId?: string,
): { agent: AgentView; events: ServerEvent[] } {
  const line = lineId(state, pipelineId);
  const seats = seatsOf(state, line);
  if (input.after !== null && !seats.includes(input.after)) {
    throw new ApiRequestError(422, "新增 agent 的內容不合格", [
      { field: "after", message: `「${input.after}」不在這條線上` },
    ]);
  }
  const id = deriveAgentId(input.displayName, Object.keys(state.agents));
  const agent: AgentView = {
    id,
    display_name: input.displayName,
    duty: input.duty,
    kind: input.kind,
    look: input.look,
    builtin: false,
    llm: input.llm,
    // An execution seat calls no model: it only names the sandbox it runs in.
    effective_llm: input.kind === "run" ? REPLAY_SANDBOX : resolveLlmLocal(input.llm, project(state), llmEnv(state)),
  };
  const next = insertSeat(seats, input.after, id);
  return {
    agent,
    events: [
      { event: "agent:joined", pipeline_id: line, data: { agent, pipeline_id: line, position: next.indexOf(id) } },
      pipelineEvent(state, next, [...roster(state), agent], line),
    ],
  };
}

/** `PUT /pipelines/{id}` with seats: who left, who joined, then the new lineup. */
export function fakeSetSeats(state: FactoryState, seats: string[], pipelineId?: string): ServerEvent[] {
  const line = lineId(state, pipelineId);
  const before = seatsOf(state, line);
  const events: ServerEvent[] = [];
  for (const id of before) {
    if (!seats.includes(id)) {
      events.push({ event: "agent:left", pipeline_id: line, data: { agent_id: id, pipeline_id: line } });
    }
  }
  seats.forEach((id, position) => {
    const agent = state.agents[id];
    if (agent && !before.includes(id)) {
      events.push({ event: "agent:joined", pipeline_id: line, data: { agent, pipeline_id: line, position } });
    }
  });
  events.push(pipelineEvent(state, seats, roster(state), line));
  return events;
}

/** `DELETE /agents/{id}`: leaves every line, then the roster no longer lists it. */
export function fakeDeleteAgent(state: FactoryState, id: string): ServerEvent[] {
  const rest = roster(state).filter((a) => a.id !== id);
  const events: ServerEvent[] = [];
  const lines = state.pipelines.filter((p) => p.seats.includes(id));
  for (const p of lines) {
    events.push({ event: "agent:left", pipeline_id: p.id, data: { agent_id: id, pipeline_id: p.id } });
  }
  // On the bench it changes no line: the default line's event still carries the new roster.
  for (const p of lines.length ? lines : [{ id: lineId(state), seats: seatsOf(state, lineId(state)) }]) {
    events.push(pipelineEvent(state, p.seats.filter((s) => s !== id), rest, p.id));
  }
  return events;
}

/** `PUT /pipelines/{id}` with a name or rule only (its seats do not change). */
export function fakeUpdatePipeline(state: FactoryState, pipelineId: string, change: Pick<PutPipelineRequest, "name" | "route">): ServerEvent[] {
  if (!state.pipelines.some((p) => p.id === pipelineId)) throw new ApiRequestError(404, `找不到這條線：${pipelineId}`, []);
  return [pipelineEvent(state, seatsOf(state, pipelineId), roster(state), pipelineId, change)];
}

/** `POST /pipelines`: a new line (never the default), running at once. Refusals as the server's. */
export function fakeCreatePipeline(state: FactoryState, req: NewPipelineRequest): { pipeline: PipelineView; events: ServerEvent[] } {
  const taken = new Set(state.pipelines.map((p) => p.id));
  const id = req.id ?? Array.from({ length: 98 }, (_, n) => `line-${n + 2}`).find((x) => !taken.has(x))!;
  if (taken.has(id)) throw new ApiRequestError(409, `線的 id「${id}」已經有了`, []);
  if (state.pipelines.length >= LIMITS.pipelines) {
    throw new ApiRequestError(409, `一個專案最多 ${LIMITS.pipelines} 條線，請先刪掉一條`, []);
  }
  const pipeline: PipelineView = { id, name: req.name.trim(), seats: [...(req.seats ?? [])], pending_seats: null, is_default: false, route: req.route ?? null };
  return {
    pipeline,
    events: [
      {
        event: "pipeline:updated",
        pipeline_id: id,
        data: { pipeline: { id, name: pipeline.name, seats: pipeline.seats, route: pipeline.route, is_default: false }, agents: roster(state) },
      },
    ],
  };
}

/**
 * `DELETE /pipelines/{id}`: not the default line, nor one with a task on it (409). `busyTask` is
 * the task the caller sees on that line, if any.
 */
export function fakeDeletePipeline(state: FactoryState, pipelineId: string, busyTask: string | null): ServerEvent[] {
  if (!state.pipelines.some((p) => p.id === pipelineId)) throw new ApiRequestError(404, `找不到這條線：${pipelineId}`, []);
  if (pipelineId === defaultLineId(state.pipelines)) throw new ApiRequestError(409, "預設的線不能刪除", []);
  if (busyTask) throw new ApiRequestError(409, `這條線正在處理 ${busyTask}，等它結束再刪`, []);
  return [{ event: "pipeline:removed", pipeline_id: pipelineId, data: { pipeline_id: pipelineId } }];
}

/** `PUT /settings`: every agent's effective model is recomputed; `effective` says when it applies. */
export function fakeSetProjectLlm(state: FactoryState, choice: LlmChoice, effective: Effective = "now"): ServerEvent[] {
  const env = llmEnv(state);
  const agents = roster(state).map((a) => (a.kind === "run" ? a : { ...a, effective_llm: resolveLlmLocal(a.llm, choice, env) }));
  return [{ event: "llm:updated", data: { project_llm: choice, agents, effective } }];
}

/** `pipeline:pending` for a lineup change that waits for the task in flight (§6.3). */
export function pendingEvent(seats: string[], taskId: string, pipelineId: string = MAIN_PIPELINE): ServerEvent {
  return {
    event: "pipeline:pending",
    pipeline_id: pipelineId,
    data: { pipeline_id: pipelineId, seats: [...seats], reason: "task_in_flight", task_id: taskId },
  };
}

/** Seats of the last `pipeline:updated` among `events` (the lineup a fake change ends with). */
export function finalSeats(events: ServerEvent[]): string[] {
  for (let i = events.length - 1; i >= 0; i--) {
    const e = events[i]!;
    if (e.event === "pipeline:updated") return [...e.data.pipeline.seats];
  }
  return [];
}

/** Line of the last `pipeline:updated` among `events`, if any. */
export function finalLine(events: ServerEvent[]): string | null {
  for (let i = events.length - 1; i >= 0; i--) {
    const e = events[i]!;
    if (e.event === "pipeline:updated") return e.data.pipeline.id;
  }
  return null;
}
