// Lines (live-action-hud plan 10.1; F16b): a rule in words, the line a new task would take, and the
// checks of the lines panel. The server stays the authority (422 / 409 with its own text).

import type { TaskRun } from "../types/api";
import type { PipelineRoute, PipelineView, Priority, TaskRecord } from "../types/events";
import { PRIORITY_OPTIONS } from "./approval";
import { defaultLineId } from "../state/deskKey";
import { LIMITS } from "./validation";

const LINE_ID_RE = /^[a-z][a-z0-9-]{1,23}$/;

const priorityLabel = (p: string) => PRIORITY_OPTIONS.find((o) => o.value === p)?.label ?? p;

/** "優先序是 緊急、高，且標題符合 /urgent/"; null without a rule (the line takes only tasks naming it). */
export function describeRoute(route: PipelineRoute | null | undefined): string | null {
  if (!route) return null;
  const parts: string[] = [];
  if (route.priority_in?.length) parts.push(`優先序是 ${route.priority_in.map(priorityLabel).join("、")}`);
  if (route.title_regex) parts.push(`標題符合 /${route.title_regex}/`);
  return parts.length ? parts.join("，且") : null;
}

/** Python's `re.search(pattern, title, re.IGNORECASE)` as near as JavaScript gets (for a preview only). */
function titleMatches(pattern: string, title: string): boolean {
  try {
    return new RegExp(pattern, "i").test(title);
  } catch {
    return false;
  }
}

/** Mirror of the server's `route_matches`. */
export function routeMatches(route: PipelineRoute | null | undefined, title: string, priority: Priority): boolean {
  if (!route) return false;
  if (route.title_regex !== undefined && !titleMatches(route.title_regex, title)) return false;
  if (route.priority_in !== undefined && !route.priority_in.includes(priority)) return false;
  return true;
}

/** The line a task with this title and priority goes to when it names none (mirror of `select_pipeline`). */
export function previewLine(pipelines: readonly PipelineView[], title: string, priority: Priority): string {
  const def = defaultLineId(pipelines);
  return pipelines.find((p) => p.id !== def && routeMatches(p.route, title, priority))?.id ?? def;
}

export interface LineFormValues {
  /** "" = the server makes one. */
  id: string;
  name: string;
  priorityIn: Priority[];
  /** "" = no title rule. */
  titleRegex: string;
}

export type LineFormErrors = Partial<Record<"id" | "name" | "titleRegex", string>>;

export function validateLineForm(v: LineFormValues, takenIds: readonly string[], isNew: boolean): LineFormErrors {
  const errors: LineFormErrors = {};
  const name = v.name.trim();
  if (name === "") errors.name = "線的名稱要填。";
  else if (Array.from(name).length > LIMITS.pipelineName) errors.name = `線的名稱最多 ${LIMITS.pipelineName} 個字。`;
  if (isNew && v.id !== "") {
    if (!LINE_ID_RE.test(v.id)) errors.id = "id 要 2–24 個字元：小寫英文字母開頭，只能有小寫字母、數字和 -。";
    else if (takenIds.includes(v.id)) errors.id = `id「${v.id}」已經有了。`;
  }
  if (v.titleRegex !== "") {
    if (v.titleRegex.length > LIMITS.routeRegex) errors.titleRegex = `正規表示式最多 ${LIMITS.routeRegex} 個字。`;
    else {
      try {
        new RegExp(v.titleRegex);
      } catch {
        errors.titleRegex = "這不是合格的正規表示式。";
      }
    }
  }
  return errors;
}

/** The rule a form describes, or null for none. */
export function routeOf(v: Pick<LineFormValues, "priorityIn" | "titleRegex">): PipelineRoute | null {
  const route: PipelineRoute = {};
  if (v.priorityIn.length) route.priority_in = PRIORITY_OPTIONS.map((o) => o.value).filter((p) => v.priorityIn.includes(p));
  if (v.titleRegex !== "") route.title_regex = v.titleRegex;
  return Object.keys(route).length ? route : null;
}

/** "快線（指定）", or "依規則（這次跑在「快線」）" from the newest run (Task 43b). */
export function lineText(task: Pick<TaskRecord, "pipeline_id">, runs: readonly Pick<TaskRun, "pipeline_id">[], lines: readonly PipelineView[]): string {
  const name = (id: string) => lines.find((p) => p.id === id)?.name ?? id;
  if (task.pipeline_id) return `${name(task.pipeline_id)}（指定）`;
  const ranOn = runs[0]?.pipeline_id;
  return ranOn ? `依規則（這次跑在「${name(ranOn)}」）` : "依規則";
}
