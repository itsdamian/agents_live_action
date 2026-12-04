// Desks are per line and seat (live-action-hud plan 10.2a E-e): the same agent on two lines has a
// desk on each floor. The key of a desk on the default line is the seat id itself, so a project with
// one line keys its desks exactly as before; a desk on another line is "<line>/<seat>" ("/" is never
// part of an id).

import type { PipelineView } from "../types/events";

export const DEFAULT_PIPELINE_ID = "main";

/** The default line: the one marked so, else the first (a recording from before several lines). */
export function defaultLineId(pipelines: readonly PipelineView[]): string {
  return pipelines.find((p) => p.is_default)?.id ?? pipelines[0]?.id ?? DEFAULT_PIPELINE_ID;
}

export function deskKey(pipelineId: string | null | undefined, seatId: string, defaultId: string): string {
  return !pipelineId || pipelineId === defaultId ? seatId : `${pipelineId}/${seatId}`;
}

/** The seat (agent id) of a desk key. */
export function seatOf(key: string): string {
  return key.slice(key.lastIndexOf("/") + 1);
}

/** The line of a desk key. */
export function lineOf(key: string, defaultId: string): string {
  const i = key.lastIndexOf("/");
  return i === -1 ? defaultId : key.slice(0, i);
}
