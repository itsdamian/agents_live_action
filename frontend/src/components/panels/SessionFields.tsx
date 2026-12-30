// The settings of a session line in the line editor (specs/claude-session-lines, Task 22).

import { useId } from "react";
import { INSTRUCTIONS_MAX, NUMBER_FIELDS, type NumberField, type SessionForm, type SessionFormErrors } from "../../lib/sessionLine";
import { useFactoryState } from "../../state/FactoryProvider";
import ui from "../../styles/ui.module.css";
import styles from "./LinesPanel.module.css";

export interface SessionFieldsProps {
  value: SessionForm;
  errors: SessionFormErrors;
  onChange: (change: Partial<SessionForm>) => void;
}

const HINTS: Partial<Record<NumberField, string>> = { max_total: "填 0：lead 自己完成，不找人幫忙。" };

export function SessionFields({ value, errors, onChange }: SessionFieldsProps) {
  const models = useFactoryState().llm?.models ?? [];
  const uid = useId();
  const described = (key: keyof SessionFormErrors) => ({
    "aria-invalid": errors[key] ? (true as const) : undefined,
    "aria-describedby": errors[key] ? `${uid}-${key}` : undefined,
  });
  const error = (key: keyof SessionFormErrors) =>
    errors[key] && <p id={`${uid}-${key}`} className={ui.err} role="alert">{errors[key]}</p>;

  return (
    <>
      <label className={ui.field}>
        <span>Lead 的名稱</span>
        <input className={ui.input} value={value.lead_name} onChange={(e) => onChange({ lead_name: e.target.value })} autoComplete="off" {...described("lead_name")} />
        {error("lead_name")}
      </label>
      <label className={ui.field}>
        <span>模型</span>
        <select className={ui.input} value={value.model ?? ""} onChange={(e) => onChange({ model: e.target.value || null })}>
          <option value="">跟專案預設</option>
          {models.map((m) => <option key={m.id} value={m.id}>{m.label}</option>)}
        </select>
      </label>
      <fieldset className={`${ui.fieldset} ${ui.wide}`}>
        <legend className={ui.legend}>分工方式</legend>
        <div className={ui.radios}>
          <label>
            <input type="radio" name={`${uid}-delegation`} checked={value.delegation === "auto"} onChange={() => onChange({ delegation: "auto" })} />
            Lead 自己判斷
          </label>
          <label>
            <input type="radio" name={`${uid}-delegation`} checked={value.delegation === "encourage"} onChange={() => onChange({ delegation: "encourage" })} />
            鼓勵分工
          </label>
        </div>
        <p className={ui.hint}>鼓勵分工：各自獨立的部分盡量分給不同人同時做，通常比較快，也比較貴。</p>
      </fieldset>
      {(Object.keys(NUMBER_FIELDS) as NumberField[]).map((key) => {
        const f = NUMBER_FIELDS[key];
        return (
          <label key={key} className={ui.field}>
            <span>{f.label}（{f.min}–{f.max} {f.unit}）</span>
            <input className={ui.input} inputMode={f.whole ? "numeric" : "decimal"} value={value[key]} onChange={(e) => onChange({ [key]: e.target.value })} autoComplete="off" {...described(key)} />
            {error(key)}
            {HINTS[key] && <span className={styles.note}>{HINTS[key]}</span>}
          </label>
        );
      })}
      <label className={`${ui.field} ${ui.wide}`}>
        <span>額外指示（選填，最多 {INSTRUCTIONS_MAX} 字）</span>
        <textarea className={ui.input} value={value.instructions} onChange={(e) => onChange({ instructions: e.target.value })} placeholder="這條線只處理後端，不要改前端。" {...described("instructions")} />
        {error("instructions")}
      </label>
    </>
  );
}
