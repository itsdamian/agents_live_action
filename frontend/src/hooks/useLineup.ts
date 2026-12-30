// Lineup actions shared by the stage (×), the bench, the add-agent form and the lines panel.
// Every seat change is about one line (the default line when none is named; F16b). Live mode calls
// the REST API (plan §7.1); replay mode plays the events the server would send.

import { useCallback, useState } from "react";
import { ApiRequestError } from "../net/api";
import { useToasts } from "../components/panels/Toasts";
import {
  fakeCreateAgent,
  fakeCreatePipeline,
  fakeDeleteAgent,
  fakeDeletePipeline,
  fakeSetSeats,
  fakeUpdatePipeline,
  finalLine,
  finalSeats,
  pendingEvent,
  type NewAgentInput,
} from "../lib/fakeServer";
import { deferUntilTaskEnds } from "../lib/replayDeferred";
import { defaultLineId, seatOf } from "../state/deskKey";
import { selectLineTaskId } from "../state/selectors";
import { validateSeats } from "../lib/validation";
import { useFactoryEnv, useFactoryState } from "../state/FactoryProvider";
import type { Effective, NewPipelineRequest, PutPipelineRequest } from "../types/api";
import type { ServerEvent } from "../types/events";

export interface ActionResult {
  ok: boolean;
  /** Readable failure (server `detail` or a local reason). */
  message?: string;
  /** Server's `errors` list (strings only), shown under the form. */
  errors?: string[];
  effective?: Effective;
}

export interface NewAgentRequestInput extends NewAgentInput {
  prompt: string;
  /** The line to seat it on; omitted = the default line. */
  pipelineId?: string;
}

const NEXT_TASK_TEXT = "編制已排好，下一張任務開始時生效。";

/** One server `errors` item as a line: a string, or the backend's `{field?, message}`. */
function errorLine(e: unknown): string | null {
  if (typeof e === "string") return e;
  if (typeof e === "object" && e !== null && typeof (e as { message?: unknown }).message === "string") {
    return (e as { message: string }).message;
  }
  return null;
}

function failure(err: unknown): ActionResult {
  if (err instanceof ApiRequestError) {
    return { ok: false, message: err.detail, errors: err.errors.map(errorLine).filter((e): e is string => e !== null && e !== "") };
  }
  return { ok: false, message: "送出失敗，請再試一次。" };
}

export function useLineup() {
  const env = useFactoryEnv();
  const state = useFactoryState();
  const toasts = useToasts();
  const [busy, setBusy] = useState(false);
  const project = env.projectId ?? state.projectId;
  const defaultLine = defaultLineId(state.pipelines);
  /** Seat ids of a line in order (the default line when not named). */
  const seatsOf = (pipelineId: string = defaultLine): string[] =>
    state.pipelines.find((p) => p.id === pipelineId)?.seats ?? [];
  const lineName = (pipelineId: string) => state.pipelines.find((p) => p.id === pipelineId)?.name ?? pipelineId;

  const play = (events: Parameters<NonNullable<typeof env.replay>["emit"]>[0][]): boolean => {
    if (!env.replay) {
      toasts.push({ kind: "error", text: "回放還沒準備好。" });
      return false;
    }
    events.forEach((e) => env.replay!.emit(e));
    return true;
  };

  /**
   * Replay's answer to a lineup change: at once when its line is idle, else 202 next_task like the
   * server (only that line's task holds it back).
   */
  const replayAnswer = (events: ServerEvent[]): ActionResult => {
    const line = finalLine(events) ?? defaultLine;
    const taskId = selectLineTaskId(state, line);
    if (!taskId || !env.replay) {
      return play(events) ? { ok: true, effective: "now" } : { ok: false, message: "回放還沒準備好。" };
    }
    play([pendingEvent(finalSeats(events), taskId, line)]);
    deferUntilTaskEnds(env.replay, taskId, events);
    return { ok: true, effective: "next_task" };
  };

  const run = useCallback(
    async (call: () => Promise<ActionResult>): Promise<ActionResult> => {
      setBusy(true);
      try {
        return await call();
      } finally {
        setBusy(false);
      }
    },
    [],
  );

  /** `onStage`: the change makes a desk arrive or leave now, which LiveAnnouncer already speaks. */
  const notify = (r: ActionResult, doneText: string, onStage = true) => {
    if (!r.ok) toasts.push({ kind: "error", text: r.message ?? "操作失敗。" });
    else if (r.effective === "next_task") toasts.push({ kind: "info", text: NEXT_TASK_TEXT });
    else toasts.push({ kind: "success", text: doneText, silent: onStage });
  };

  /** Create an agent and seat it (`POST /agents`). The caller shows field errors. */
  const createAgent = (input: NewAgentRequestInput): Promise<ActionResult> =>
    run(async () => {
      let result: ActionResult;
      if (env.mode === "replay") {
        try {
          result = replayAnswer(fakeCreateAgent(state, input, input.pipelineId).events);
        } catch (err) {
          result = failure(err);
        }
      } else if (!project) {
        result = { ok: false, message: "還沒有連上專案。" };
      } else {
        try {
          const res = await env.api.createAgent(project, {
            display_name: input.displayName,
            duty: input.duty,
            // An execution seat has no prompt (the server refuses one).
            ...(input.kind === "run" ? {} : { prompt: input.prompt }),
            kind: input.kind,
            look: input.look,
            llm: input.kind === "run" ? null : input.llm,
            after: input.after,
            ...(input.pipelineId ? { pipeline_id: input.pipelineId } : {}),
          });
          result = { ok: true, effective: res.effective };
        } catch (err) {
          result = failure(err);
        }
      }
      if (result.ok) notify(result, `${input.displayName} 報到了。`);
      return result;
    });

  /** Replace a line's seats (`PUT /pipelines/{id}`), after checking them locally. */
  const setSeats = (pipelineId: string, seats: string[], doneText: string): Promise<ActionResult> =>
    run(async () => {
      const problem = validateSeats(seats, state.agents);
      let result: ActionResult;
      if (problem) {
        result = { ok: false, message: problem };
      } else if (env.mode === "replay") {
        result = replayAnswer(fakeSetSeats(state, seats, pipelineId));
      } else if (!project) {
        result = { ok: false, message: "還沒有連上專案。" };
      } else {
        try {
          const res = await env.api.putPipeline(project, pipelineId, { seats });
          result = { ok: true, effective: res.effective };
        } catch (err) {
          result = failure(err);
        }
      }
      notify(result, doneText);
      return result;
    });

  /** With several lines a toast names the line the change was on. */
  const onLine = (pipelineId: string) => (state.pipelines.length > 1 ? `（${lineName(pipelineId)}）` : "");

  const removeSeat = (id: string, pipelineId: string = defaultLine) => {
    const name = state.agents[id]?.display_name ?? id;
    return setSeats(pipelineId, seatsOf(pipelineId).filter((s) => s !== id), `${name} 離開座位了${onLine(pipelineId)}。`);
  };

  const seatBack = (id: string, pipelineId: string = defaultLine) => {
    const name = state.agents[id]?.display_name ?? id;
    return setSeats(pipelineId, [...seatsOf(pipelineId).filter((s) => s !== id), id], `${name} 回座了${onLine(pipelineId)}。`);
  };

  /** Apply events to the replay at once (a line added, renamed or removed waits for nothing). */
  const replayNow = (make: () => ServerEvent[]): ActionResult => {
    try {
      const events = make();
      return play(events) ? { ok: true, effective: "now" } : { ok: false, message: "回放還沒準備好。" };
    } catch (err) {
      return failure(err);
    }
  };

  /** Add a line (`POST /pipelines`). The caller shows `errors`. */
  const createPipeline = (req: NewPipelineRequest): Promise<ActionResult> =>
    run(async () => {
      let result: ActionResult;
      const problem = req.seats ? validateSeats(req.seats, state.agents) : null;
      if (problem) {
        result = { ok: false, message: problem };
      } else if (env.mode === "replay") {
        result = replayNow(() => fakeCreatePipeline(state, req).events);
      } else if (!project) {
        result = { ok: false, message: "還沒有連上專案。" };
      } else {
        try {
          await env.api.createPipeline(project, req);
          result = { ok: true, effective: "now" };
        } catch (err) {
          result = failure(err);
        }
      }
      if (result.ok) notify(result, `新增了「${req.name.trim()}」。`, false);
      return result;
    });

  /**
   * Change a line's seats, name or rule (`PUT /pipelines/{id}`, one request). A seat change waits
   * for the task on that line (202 next_task); a name or rule applies at once.
   */
  const updatePipeline = (pipelineId: string, change: PutPipelineRequest): Promise<ActionResult> =>
    run(async () => {
      let result: ActionResult;
      const problem = change.seats ? validateSeats(change.seats, state.agents) : null;
      const meta = { ...(change.name !== undefined ? { name: change.name } : {}), ...(change.route !== undefined ? { route: change.route } : {}) };
      if (problem) {
        result = { ok: false, message: problem };
      } else if (env.mode === "replay") {
        // The rename / rule first (the seat events may wait for the line's task).
        result = Object.keys(meta).length ? replayNow(() => fakeUpdatePipeline(state, pipelineId, meta)) : { ok: true, effective: "now" };
        if (result.ok && change.seats) {
          // Built from the state before the rename: carry the new name / rule, or they would be undone.
          const events = fakeSetSeats(state, change.seats, pipelineId).map((e) =>
            e.event === "pipeline:updated" ? { ...e, data: { ...e.data, pipeline: { ...e.data.pipeline, ...meta } } } : e,
          );
          result = replayAnswer(events);
        }
      } else if (!project) {
        result = { ok: false, message: "還沒有連上專案。" };
      } else {
        try {
          const res = await env.api.putPipeline(project, pipelineId, change);
          result = { ok: true, effective: res.effective };
        } catch (err) {
          result = failure(err);
        }
      }
      if (result.ok) notify(result, `「${change.name?.trim() || lineName(pipelineId)}」已更新。`, false);
      return result;
    });

  /** Remove a line (`DELETE /pipelines/{id}`); its queued tasks go to the default line. */
  const deletePipeline = (pipelineId: string): Promise<ActionResult> =>
    run(async () => {
      const name = lineName(pipelineId);
      let result: ActionResult;
      if (env.mode === "replay") {
        result = replayNow(() => fakeDeletePipeline(state, pipelineId, selectLineTaskId(state, pipelineId)));
      } else if (!project) {
        result = { ok: false, message: "還沒有連上專案。" };
      } else {
        try {
          await env.api.deletePipeline(project, pipelineId);
          result = { ok: true, effective: "now" };
        } catch (err) {
          result = failure(err);
        }
      }
      notify(result, `「${name}」已刪除，排隊中的任務改走${lineName(defaultLine)}。`, false);
      return result;
    });

  /** Delete a custom agent (`DELETE /agents/{id}`). */
  const deleteAgent = (id: string): Promise<ActionResult> =>
    run(async () => {
      const agent = state.agents[id];
      const name = agent?.display_name ?? id;
      let result: ActionResult;
      if (agent?.builtin) {
        result = { ok: false, message: "內建同事不能刪除。" };
      } else if (env.mode === "replay") {
        result = replayAnswer(fakeDeleteAgent(state, id));
      } else if (!project) {
        result = { ok: false, message: "還沒有連上專案。" };
      } else {
        try {
          const res = await env.api.deleteAgent(project, id);
          result = { ok: true, effective: res.effective };
        } catch (err) {
          result = failure(err);
        }
      }
      // Deleting someone on the bench changes no desk, so only the toast can say it.
      notify(result, `${name} 已刪除。`, Object.keys(state.desks).some((key) => seatOf(key) === id));
      return result;
    });

  return { busy, defaultLine, seatsOf, createAgent, removeSeat, seatBack, deleteAgent, createPipeline, updatePipeline, deletePipeline };
}
