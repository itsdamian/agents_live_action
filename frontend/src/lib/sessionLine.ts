// A session line (specs/claude-session-lines, plan S1): one task is one Claude Code session, whose lead
// shares the work out. The settings as a form; the server (models/session_line.py) stays the authority.

import type { PipelineView, SessionSettings } from "../types/events";

export const LEAD_ID = "lead";
export const INSTRUCTIONS_MAX = 4000;
export const LEAD_NAME_MAX = 14;

export const SESSION_DEFAULTS: SessionSettings = {
  lead_name: "Lead",
  model: null,
  delegation: "auto",
  instructions: "",
  max_concurrent: 4,
  max_total: 10,
  budget_usd: 2,
  timeout_min: 30,
};

export type NumberField = "max_concurrent" | "max_total" | "budget_usd" | "timeout_min";

export const NUMBER_FIELDS: Record<NumberField, { label: string; unit: string; min: number; max: number; whole: boolean }> = {
  max_concurrent: { label: "同時人數", unit: "人", min: 1, max: 8, whole: true },
  max_total: { label: "累計人數", unit: "人", min: 0, max: 30, whole: true },
  budget_usd: { label: "每張任務的費用上限", unit: "美元", min: 0.1, max: 20, whole: false },
  timeout_min: { label: "每張任務的時間上限", unit: "分鐘", min: 5, max: 120, whole: true },
};

/** What the form holds: numbers stay text until they are sent. */
export type SessionForm = Omit<SessionSettings, NumberField> & Record<NumberField, string>;
export type SessionFormErrors = Partial<Record<NumberField | "lead_name" | "instructions", string>>;

export const isSessionLine = (p: Pick<PipelineView, "mode"> | undefined): boolean => p?.mode === "session";

/** Lines an agent can be seated on, and the one a form means: the picked one, else the default, else the first. */
export function seatLine(lines: readonly PipelineView[], picked: string | null, defaultLine: string): { lines: PipelineView[]; line: string | null } {
  const open = lines.filter((p) => !isSessionLine(p));
  const line = open.find((p) => p.id === picked) ?? open.find((p) => p.id === defaultLine) ?? open[0];
  return { lines: open, line: line?.id ?? null };
}

export const NO_SEAT_LINE = "現在的線都由 lead 自己分工，沒有座位可以坐。先到「生產線」新增一條固定座位的線。";

export function sessionForm(s: SessionSettings = SESSION_DEFAULTS): SessionForm {
  return {
    ...s, max_concurrent: String(s.max_concurrent), max_total: String(s.max_total), budget_usd: String(s.budget_usd), timeout_min: String(s.timeout_min),
  };
}

export function validateNumber(field: NumberField, text: string): string | null {
  const { min, max, whole } = NUMBER_FIELDS[field];
  const n = Number(text);
  if (text.trim() !== "" && Number.isFinite(n) && n >= min && n <= max && (!whole || Number.isInteger(n))) return null;
  return `要填 ${min}–${max} 的${whole ? "整數" : "數字"}。`;
}

export function validateSessionForm(f: SessionForm): SessionFormErrors {
  const errors: SessionFormErrors = {};
  const name = Array.from(f.lead_name.trim()).length;
  if (name === 0 || name > LEAD_NAME_MAX) errors.lead_name = `lead 的名稱要 1–${LEAD_NAME_MAX} 個字。`;
  if (Array.from(f.instructions).length > INSTRUCTIONS_MAX) errors.instructions = `額外指示最多 ${INSTRUCTIONS_MAX} 個字。`;
  for (const field of Object.keys(NUMBER_FIELDS) as NumberField[]) {
    const error = validateNumber(field, f[field]);
    if (error) errors[field] = error;
  }
  return errors;
}

/** The settings a checked form stands for. */
export function sessionOf(f: SessionForm): SessionSettings {
  return {
    lead_name: f.lead_name.trim(), model: f.model, delegation: f.delegation, instructions: f.instructions,
    max_concurrent: Number(f.max_concurrent), max_total: Number(f.max_total), budget_usd: Number(f.budget_usd), timeout_min: Number(f.timeout_min),
  };
}

export const sameSession = (a: SessionSettings, b: SessionSettings): boolean =>
  (Object.keys(SESSION_DEFAULTS) as (keyof SessionSettings)[]).every((k) => a[k] === b[k]);

/** One line in words for the list of lines. */
export function describeSession(s: SessionSettings): string {
  const people = s.max_total === 0 ? "自己完成，不找人幫忙" : `最多同時 ${s.max_concurrent} 人、累計 ${s.max_total} 人`;
  return `${s.lead_name} 帶隊，${people}；每張任務上限 $${s.budget_usd}、${s.timeout_min} 分鐘。`;
}
