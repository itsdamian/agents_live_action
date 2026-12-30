// The desks of a session line (specs/claude-session-lines, plan S12): its lead has the one seat; a desk for
// each subagent comes and goes with `session:agent`. Subagents are never part of the project's roster.

import { LEAD_ID, SESSION_DEFAULTS, isSessionLine } from "../lib/sessionLine";
import { resolveLlmLocal } from "../lib/llmChoice";
import type { AgentView, Look, PipelineView, RunningSession, SessionAgentData, SessionUsageData } from "../types/events";
import { defaultLineId, deskKey, lineOf, seatOf } from "./deskKey";
import type { FactoryState } from "./reducer";

/** Desks of subagents drawn beside the lead's; the others are counted. */
export const SUB_DESKS = 7;

export interface SubAgent {
  name: string;
  role: string;
}

/** The part of the key after the line; "~" is never part of an agent id. */
export const subSeat = (agentId: string): string => `~${agentId.replaceAll("/", "_")}`;
export const isSub = (seat: string): boolean => seat.startsWith("~");

const LOOKS: readonly Look[] = ["cap", "headset", "glasses", "bow", "antenna"];

/** Who sits at a desk: someone of the roster, the lead of a session line, or one of its subagents. */
export function agentAt(state: FactoryState, key: string): AgentView | undefined {
  const def = defaultLineId(state.pipelines);
  const seat = seatOf(key);
  const sub = state.subs[key];
  if (!sub && seat !== LEAD_ID) return state.agents[seat];
  const line = state.pipelines.find((p) => p.id === lineOf(key, def));
  if (!sub && !isSessionLine(line)) return state.agents[seat];
  const s = line?.session ?? SESSION_DEFAULTS;
  const env = { forceMock: state.forceMock, keyPresent: state.llm?.anthropic_key_present ?? true };
  const llm = resolveLlmLocal(s.model === null ? null : { provider: "anthropic", model: s.model }, state.llm?.project ?? "mock", env);
  const seated = { id: seat, kind: "make" as const, builtin: true, llm: null, effective_llm: llm };
  if (!sub) return { ...seated, display_name: s.lead_name, duty: "帶隊完成整張任務", look: "beret" };
  const n = [...seat].reduce((sum, c) => sum + c.charCodeAt(0), 0);
  return { ...seated, display_name: sub.name, duty: sub.role === "general-purpose" ? "幫忙做一部分" : sub.role, look: LOOKS[n % LOOKS.length]! };
}

export const deskName = (state: FactoryState, key: string): string => agentAt(state, key)?.display_name ?? seatOf(key);

/** The keys of the desks whose subagent is at work. */
export function subKeys(pipelines: readonly PipelineView[]): string[] {
  const def = defaultLineId(pipelines);
  return pipelines.flatMap((p) => (p.running?.agents ?? []).map((a) => deskKey(p.id, subSeat(a.agent_id), def)));
}

/** Their names by desk, for a snapshot. */
export function subsOf(pipelines: readonly PipelineView[]): Record<string, SubAgent> {
  const def = defaultLineId(pipelines);
  return Object.fromEntries(pipelines.flatMap((p) =>
    (p.running?.agents ?? []).map((a) => [deskKey(p.id, subSeat(a.agent_id), def), { name: a.name, role: a.role }])));
}

export function withUsage(running: RunningSession | null | undefined, d: SessionUsageData): RunningSession {
  const same = running?.session_id === d.session_id;
  return { task_id: d.task_id, session_id: d.session_id, cost_usd: d.cost_usd, budget_usd: d.budget_usd, agents: same ? running!.agents : [] };
}

export function withAgent(running: RunningSession, d: SessionAgentData): RunningSession {
  const { agent_id, name, role, status, action } = d;
  if (status !== "working") return { ...running, agents: running.agents.filter((a) => a.agent_id !== agent_id) };
  const agent = { agent_id, name, role, status, action };
  const known = running.agents.some((a) => a.agent_id === agent_id);
  return { ...running, agents: known ? running.agents.map((a) => (a.agent_id === agent_id ? agent : a)) : [...running.agents, agent] };
}
