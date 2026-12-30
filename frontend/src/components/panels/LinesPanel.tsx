// "生產線" (F16b): the project's lines (at most three, one default). Add a line (name, seats in order,
// a rule that routes tasks to it), change a line's seats / name / rule, delete a line that is not the
// default one. Seat changes wait for the line's task (202, like the desk "×"); a 422 lists what is
// wrong under the form; a 409 (a line busy, three lines already) shows the server's reason.

import { useEffect, useId, useRef, useState, type FormEvent } from "react";
import { useLineup } from "../../hooks/useLineup";
import { useSessionStatus } from "../../hooks/useSessionStatus";
import { PRIORITY_OPTIONS } from "../../lib/approval";
import { describeRoute, routeOf, validateLineForm, type LineFormErrors } from "../../lib/lines";
import {
  describeSession, isSessionLine, sameSession, sessionForm, sessionOf, validateSessionForm, SESSION_DEFAULTS,
  type SessionForm, type SessionFormErrors,
} from "../../lib/sessionLine";
import { LIMITS } from "../../lib/validation";
import { useFactoryState } from "../../state/FactoryProvider";
import { selectLineTaskId } from "../../state/selectors";
import ui from "../../styles/ui.module.css";
import type { AgentView, PipelineView, Priority, SessionSettings } from "../../types/events";
import { ConfirmDialog } from "./ConfirmDialog";
import { SessionFields } from "./SessionFields";
import styles from "./LinesPanel.module.css";

type Editing = { kind: "new" } | { kind: "edit"; id: string } | null;

export function LinesPanel() {
  const state = useFactoryState();
  const lineup = useLineup();
  const [editing, setEditing] = useState<Editing>(null);
  const [deleting, setDeleting] = useState<PipelineView | null>(null);
  const full = state.pipelines.length >= LIMITS.pipelines;
  const name = (id: string) => state.agents[id]?.display_name ?? id;
  const defaultName = state.pipelines.find((p) => p.id === lineup.defaultLine)?.name ?? lineup.defaultLine;

  if (editing) {
    const line = editing.kind === "edit" ? state.pipelines.find((p) => p.id === editing.id) : undefined;
    return (
      <LineEditor
        key={editing.kind === "edit" ? editing.id : "new"}
        line={line}
        isDefault={line?.id === lineup.defaultLine}
        takenIds={state.pipelines.map((p) => p.id)}
        agents={Object.values(state.agents)}
        taskId={line ? selectLineTaskId(state, line.id) : null}
        busy={lineup.busy}
        onCancel={() => setEditing(null)}
        onSave={async (req) => {
          const r = line ? await lineup.updatePipeline(line.id, req) : await lineup.createPipeline({ ...req, name: req.name ?? "" });
          if (r.ok) setEditing(null);
          return r;
        }}
      />
    );
  }

  return (
    <div className={styles.panel}>
      <p className={ui.hint}>
        每條線一層樓，各自一次跑一張；不同線同時跑。任務沒指定線時，由上而下找第一條規則符合的線，都不符合就走「{defaultName}」。
      </p>
      <ul className={styles.lines} aria-label="生產線">
        {state.pipelines.map((p) => {
          const isDefault = p.id === lineup.defaultLine;
          const rule = describeRoute(p.route);
          const pending = state.pendingPipelines[p.id];
          return (
            <li key={p.id} className={styles.line} data-line={p.id}>
              <div className={styles.head}>
                <b className={styles.name}>{p.name}</b>
                {isDefault && <span className={styles.badge}>預設</span>}
                {isSessionLine(p) && <span className={styles.badge}>Claude Code</span>}
                <span className={styles.id}>{p.id}</span>
              </div>
              <p className={styles.seats}>{isSessionLine(p) ? describeSession(p.session ?? SESSION_DEFAULTS) : p.seats.length ? p.seats.map(name).join(" → ") : "（沒有座位）"}</p>
              <p className={ui.hint}>
                {isDefault ? "沒被其他線收走的任務都走這裡。" : rule ? `收：${rule}的任務。` : "沒有規則：只收指定這條線的任務。"}
              </p>
              {pending && <p className={ui.hint}>座位調整等「{pending.taskId}」結束後生效。</p>}
              <div className={ui.actions}>
                <button type="button" className={`${ui.btn} ${ui.small}`} onClick={() => setEditing({ kind: "edit", id: p.id })} aria-label={`編輯 ${p.name}`}>
                  編輯
                </button>
                {!isDefault && (
                  <button type="button" className={`${ui.btn} ${ui.small} ${ui.danger}`} disabled={lineup.busy} onClick={() => setDeleting(p)} aria-label={`刪除 ${p.name}`}>
                    刪除
                  </button>
                )}
              </div>
            </li>
          );
        })}
      </ul>
      <div className={ui.actions}>
        <button type="button" className={`${ui.btn} ${ui.primary}`} disabled={full} aria-describedby={full ? "lines-full" : undefined} onClick={() => setEditing({ kind: "new" })}>
          新增一條線
        </button>
        {full && (
          <p id="lines-full" className={ui.hint}>
            一個專案最多 {LIMITS.pipelines} 條線，要新增請先刪掉一條。
          </p>
        )}
      </div>
      {deleting && (
        <ConfirmDialog
          title={`刪除「${deleting.name}」？`}
          confirmLabel="刪除"
          onCancel={() => setDeleting(null)}
          onConfirm={() => {
            const id = deleting.id;
            setDeleting(null);
            void lineup.deletePipeline(id);
          }}
        >
          <p>這層樓會消失；排隊中、還沒開始的任務改走「{defaultName}」。正在跑任務的線不能刪，等它結束再刪。</p>
        </ConfirmDialog>
      )}
    </div>
  );
}

interface SaveRequest {
  id?: string;
  name?: string;
  seats?: string[];
  route?: PipelineView["route"];
  mode?: "seats" | "session";
  session?: SessionSettings;
}

interface LineEditorProps {
  line: PipelineView | undefined;
  isDefault: boolean;
  takenIds: string[];
  agents: AgentView[];
  /** The task the line is busy with: its mode can not change now. */
  taskId: string | null;
  busy: boolean;
  onCancel: () => void;
  onSave: (req: SaveRequest) => Promise<{ ok: boolean; message?: string; errors?: string[] }>;
}

function LineEditor({ line, isDefault, takenIds, agents, taskId, busy, onCancel, onSave }: LineEditorProps) {
  const isNew = line === undefined;
  const [name, setName] = useState(line?.name ?? "");
  const [id, setId] = useState("");
  const [seats, setSeats] = useState<string[]>(line && !isSessionLine(line) ? [...(line.pending_seats ?? line.seats)] : []);
  const was = isSessionLine(line) ? "session" : "seats";
  const status = useSessionStatus();
  // A new line is a session line wherever that is possible (plan S1), until the user picks.
  const [picked, setPicked] = useState<"seats" | "session" | null>(isNew ? null : was);
  const mode = picked ?? (status.reason === null ? "session" : "seats");
  const [session, setSession] = useState<SessionForm>(() => sessionForm(line?.session ?? SESSION_DEFAULTS));
  const [sessionErrors, setSessionErrors] = useState<SessionFormErrors>({});
  const [priorityIn, setPriorityIn] = useState<Priority[]>(line?.route?.priority_in ?? []);
  const [titleRegex, setTitleRegex] = useState(line?.route?.title_regex ?? "");
  const [adding, setAdding] = useState("");
  const [errors, setErrors] = useState<LineFormErrors>({});
  const [formError, setFormError] = useState<string | null>(null);
  const [serverErrors, setServerErrors] = useState<string[]>([]);
  const nameRef = useRef<HTMLInputElement>(null);
  const formRef = useRef<HTMLFormElement>(null);
  useEffect(() => nameRef.current?.focus(), []);
  useEffect(() => {
    if (Object.keys(sessionErrors).length > 0) formRef.current?.querySelector<HTMLElement>('[aria-invalid="true"]')?.focus();
  }, [sessionErrors]);
  const uid = useId();
  const byId = new Map(agents.map((a) => [a.id, a]));
  const free = agents.filter((a) => !seats.includes(a.id));
  const addValue = free.some((a) => a.id === adding) ? adding : (free[0]?.id ?? "");
  const fullSeats = seats.length >= LIMITS.seatsPerLine;

  const move = (i: number, by: -1 | 1) =>
    setSeats((s) => {
      const next = [...s];
      const [x] = next.splice(i, 1);
      next.splice(i + by, 0, x!);
      return next;
    });

  async function submit(e: FormEvent) {
    e.preventDefault();
    const found = validateLineForm({ id, name, priorityIn, titleRegex }, takenIds, isNew);
    const wrong = mode === "session" ? validateSessionForm(session) : {};
    setErrors(found);
    setSessionErrors(wrong);
    setServerErrors([]);
    setFormError(null);
    if (found.name || found.id) {
      nameRef.current?.focus();
      return;
    }
    if (found.titleRegex || Object.keys(wrong).length) return;
    if (mode === "seats" && seats.length === 0) {
      setFormError("至少要有一個座位。");
      return;
    }
    const route = isDefault ? undefined : routeOf({ priorityIn, titleRegex });
    let req: SaveRequest;
    if (isNew) {
      req = { ...(id ? { id } : {}), name: name.trim(), route, ...(mode === "session" ? { mode, session: sessionOf(session) } : { seats }) };
    } else {
      // Only what changed: an unchanged seat list must not wait for the line's task.
      req = {};
      if (name.trim() !== line.name) req.name = name.trim();
      if (mode !== was) req = { ...req, mode, ...(mode === "session" ? { session: sessionOf(session) } : { seats }) };
      else if (mode === "session") {
        if (!sameSession(sessionOf(session), line.session ?? SESSION_DEFAULTS)) req.session = sessionOf(session);
      } else if (seats.join(",") !== (line.pending_seats ?? line.seats).join(",")) req.seats = seats;
      if (!isDefault && JSON.stringify(route) !== JSON.stringify(line.route ?? null)) req.route = route;
      if (Object.keys(req).length === 0) {
        onCancel();
        return;
      }
    }
    const r = await onSave(req);
    if (!r.ok) {
      setFormError(r.message ?? "送出失敗。");
      setServerErrors(r.errors ?? []);
    }
  }

  const invalid = (key: keyof LineFormErrors) => ({
    "aria-invalid": errors[key] ? (true as const) : undefined,
    "aria-describedby": errors[key] ? `${uid}-${key}-err` : undefined,
  });
  const fieldError = (key: keyof LineFormErrors) =>
    errors[key] ? (
      <p id={`${uid}-${key}-err`} className={ui.err} role="alert">
        {errors[key]}
      </p>
    ) : null;

  return (
    <form ref={formRef} className={ui.form} onSubmit={submit} noValidate aria-label={isNew ? "新增一條線" : `編輯 ${line.name}`}>
      <label className={ui.field}>
        <span>名稱（最多 {LIMITS.pipelineName} 字）</span>
        <input ref={nameRef} className={ui.input} value={name} onChange={(e) => setName(e.target.value)} placeholder="快線" autoComplete="off" {...invalid("name")} />
        {fieldError("name")}
      </label>
      {isNew && (
        <label className={ui.field}>
          <span>id（選填，不填會自動產生）</span>
          <input className={ui.input} value={id} onChange={(e) => setId(e.target.value.trim())} placeholder="fast" autoComplete="off" {...invalid("id")} />
          {fieldError("id")}
        </label>
      )}
      <fieldset className={`${ui.fieldset} ${ui.wide}`} aria-describedby={`${uid}-mode-hint`}>
        <legend className={ui.legend}>這條線怎麼工作</legend>
        <div className={ui.radios}>
          <label>
            <input type="radio" name={`${uid}-mode`} checked={mode === "session"} disabled={was !== "session" && (status.reason !== null || taskId !== null)} onChange={() => setPicked("session")} />
            Claude Code session（lead 自己分工）
          </label>
          <label>
            <input type="radio" name={`${uid}-mode`} checked={mode === "seats"} disabled={was !== "seats" && taskId !== null} onChange={() => setPicked("seats")} />
            固定座位（依序傳紙條）
          </label>
        </div>
        <p id={`${uid}-mode-hint`} className={ui.hint}>
          {taskId !== null
            ? `「${taskId}」還在這條線上，做完之後才能換工作方式；其他設定從下一張任務開始生效。`
            : status.reason !== null && was !== "session"
              ? status.loading ? "正在確認能不能用 Claude Code session…" : `現在不能用 Claude Code session：${status.reason}。`
              : mode === "session"
                ? "一張任務就是一個 Claude Code session：lead 看內容決定要不要找人、找幾個人，做完由你看過差異才寫回專案。"
                : "每個座位做完就把紙條傳給下一位。"}
        </p>
      </fieldset>
      {mode === "session" && <SessionFields value={session} errors={sessionErrors} onChange={(c) => setSession((s) => ({ ...s, ...c }))} />}
      {mode === "seats" && <fieldset className={`${ui.fieldset} ${ui.wide}`}>
        <legend className={ui.legend}>座位（依序，最多 {LIMITS.seatsPerLine} 席）</legend>
        <ol className={styles.seatList}>
          {seats.map((s, i) => {
            const label = byId.get(s)?.display_name ?? s;
            return (
              <li key={s} className={styles.seat}>
                <span className={styles.seatName}>{label}</span>
                <span className={styles.seatButtons}>
                  <button type="button" className={`${ui.btn} ${ui.small}`} disabled={i === 0} onClick={() => move(i, -1)} aria-label={`${label} 往前`}>↑</button>
                  <button type="button" className={`${ui.btn} ${ui.small}`} disabled={i === seats.length - 1} onClick={() => move(i, 1)} aria-label={`${label} 往後`}>↓</button>
                  <button type="button" className={`${ui.btn} ${ui.small} ${ui.danger}`} onClick={() => setSeats((x) => x.filter((y) => y !== s))} aria-label={`移除 ${label}`}>移除</button>
                </span>
              </li>
            );
          })}
        </ol>
        {free.length > 0 && (
          <div className={styles.add}>
            <label className={styles.addLabel}>
              <span className={ui.srOnly}>要加入的同事</span>
              <select className={ui.input} value={addValue} onChange={(e) => setAdding(e.target.value)} disabled={fullSeats}>
                {free.map((a) => (
                  <option key={a.id} value={a.id}>{a.display_name}</option>
                ))}
              </select>
            </label>
            <button type="button" className={`${ui.btn} ${ui.small}`} disabled={fullSeats || !addValue} onClick={() => setSeats((x) => [...x, addValue])}>
              加到最後
            </button>
          </div>
        )}
        {!isNew && line.pending_seats && <p className={ui.hint}>這條線有座位調整在等目前的任務結束；這裡顯示的是調整後的座位。</p>}
      </fieldset>}
      {!isDefault && (
        <fieldset className={`${ui.fieldset} ${ui.wide}`}>
          <legend className={ui.legend}>規則（沒指定線的任務，符合就走這條；都不填 = 只收指定這條線的任務）</legend>
          <div className={ui.radios} role="group" aria-label="優先序">
            {PRIORITY_OPTIONS.map((o) => (
              <label key={o.value}>
                <input
                  type="checkbox"
                  checked={priorityIn.includes(o.value)}
                  onChange={(e) => setPriorityIn((x) => (e.target.checked ? [...x, o.value] : x.filter((y) => y !== o.value)))}
                />{" "}
                {o.label}
              </label>
            ))}
          </div>
          <label className={styles.regex}>
            <span>標題符合（正規表示式，不分大小寫，選填）</span>
            <input className={ui.input} value={titleRegex} onChange={(e) => setTitleRegex(e.target.value)} placeholder="hotfix|緊急" autoComplete="off" {...invalid("titleRegex")} />
            {fieldError("titleRegex")}
          </label>
          <p className={ui.hint}>兩項都填時要同時符合。</p>
        </fieldset>
      )}
      <div className={`${ui.actions} ${ui.wide}`}>
        <button type="submit" className={`${ui.btn} ${ui.primary}`} disabled={busy}>
          {isNew ? "新增" : "儲存"}
        </button>
        <button type="button" className={ui.btn} onClick={onCancel}>
          取消
        </button>
        {formError && (
          <div role="alert">
            <p className={ui.err}>{formError}</p>
            {serverErrors.map((m) => (
              <p key={m} className={ui.err}>{m}</p>
            ))}
          </div>
        )}
      </div>
    </form>
  );
}
