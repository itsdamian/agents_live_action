// "評估編制" (plan §8, D19): the server looks at the project and proposes a line; a person changes what
// they like and accepts or rejects it. Nothing changes before that.
//
// The proposal lives on the server: closing the panel, a reload or a restart of the backend do not
// lose it. Changes not sent yet are only here.

import { useEffect, useId, useRef, useState } from "react";
import { useLineup } from "../../hooks/useLineup";
import { agentColor } from "../../lib/colors";
import { DEFAULT_VALUE, fromSelectValue, llmOptions, toSelectValue } from "../../lib/llmChoice";
import { deriveAgentId, LIMITS } from "../../lib/validation";
import { ApiRequestError } from "../../net/api";
import { useFactoryEnv, useFactoryState } from "../../state/FactoryProvider";
import ui from "../../styles/ui.module.css";
import type { FieldError, ProposedSeat, StaffingView } from "../../types/api";
import { LOOKS, type Look } from "../../types/events";
import { LOOK_LABELS } from "../roster/AddAgentForm";
import { Avatar } from "../stage/Avatar";
import { usePanels } from "./PanelsContext";
import styles from "./StaffingPanel.module.css";
import { useToasts } from "./Toasts";

export const POLL_MS = 700;
export const SEATS = { min: 2, max: 6 } as const;
const BUILTIN = ["pm", "swe", "qa"] as const;
const PHASES: Record<string, string> = { scan: "正在看專案裡有什麼…", summarize: "正在讀文件…", propose: "正在想編制…" };
const wait = (ms: number) => new Promise((r) => setTimeout(r, ms));
const KIND_LABELS = { make: "做事", check: "把關", run: "執行" } as const;
const textOf = (err: unknown) => (err instanceof ApiRequestError ? err.detail : "出了點問題，請再試一次。");

/** A seat being edited; `key` stays the same while its id changes. */
interface Draft {
  key: number;
  /** Built in or already in the project: seated by id, only the model can be chosen. */
  known: boolean;
  seat: ProposedSeat;
}
type SeatErrors = Record<number, Record<string, string>>;

export function StaffingPanel() {
  const env = useFactoryEnv();
  if (env.mode === "replay") return <p className={ui.hint}>回放模式沒有後端，不能評估編制。</p>;
  if (!env.projectId) return <p className={ui.hint}>還沒有連上專案。</p>;
  return <ProjectStaffing key={env.projectId} project={env.projectId} />;
}

function ProjectStaffing({ project }: { project: string }) {
  const { api } = useFactoryEnv();
  const [loaded, setLoaded] = useState(false);
  const [proposalId, setProposalId] = useState<string | null>(null);
  const [view, setView] = useState<StaffingView | null>(null);
  const [offline, setOffline] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [starting, setStarting] = useState(false);
  const [round, setRound] = useState(0);
  /** The person pressed a button here, but the proposal had been decided elsewhere. */
  const [late, setLate] = useState(false);
  const lateRef = useRef<HTMLParagraphElement>(null);

  useEffect(() => {
    let cancelled = false;
    api.openStaffing(project).then(
      (res) => { if (!cancelled) { setProposalId(res.proposal_id); setLoaded(true); } },
      (err) => { if (!cancelled) { setError(textOf(err)); setLoaded(true); } },
    );
    return () => { cancelled = true; };
  }, [api, project]);

  // Ask until it is worked out. A lost connection is waited out.
  useEffect(() => {
    if (!proposalId) return;
    let cancelled = false;
    void (async () => {
      while (!cancelled) {
        try {
          const next = await api.staffing(project, proposalId);
          if (cancelled) return;
          setOffline(false);
          setView(next);
          if (next.status !== "running") return;
        } catch (err) {
          if (cancelled) return;
          if (err instanceof ApiRequestError && err.status >= 400 && err.status < 500) {
            setError(err.detail);
            setProposalId(null);
            return;
          }
          setOffline(true);
        }
        await wait(POLL_MS);
      }
    })();
    return () => { cancelled = true; };
  }, [api, project, proposalId, round]);

  const gone = late && view !== null && view.status !== "awaiting_review";
  useEffect(() => {
    if (gone) lateRef.current?.focus(); // the button that had focus is no longer there
  }, [gone]);

  async function start() {
    if (starting) return;
    setStarting(true);
    setLate(false);
    setError(null);
    try {
      const { proposal_id } = await api.startStaffing(project);
      setView(null);
      setProposalId(proposal_id);
    } catch (err) {
      // Someone else may have started one in the meantime: show that one.
      const open = err instanceof ApiRequestError && err.status === 409 ? await api.openStaffing(project).catch(() => null) : null;
      if (open?.proposal_id) {
        setView(null);
        setProposalId(open.proposal_id);
      } else {
        setError(textOf(err));
      }
    } finally {
      setStarting(false);
    }
  }

  if (!loaded) return <p className={ui.hint}>載入中…</p>;
  if (view?.status === "awaiting_review" && view.proposal && proposalId) {
    return <Review key={proposalId} project={project} proposalId={proposalId} view={view} onGone={() => { setLate(true); setRound((n) => n + 1); }} />;
  }
  const running = proposalId !== null && (view === null || view.status === "running");
  const failed = view?.status === "failed" ? (view.errors[0]?.message ?? "評估失敗。") : null;
  const message = error ?? failed;
  return (
    <div className={styles.intro}>
      <p className={styles.lead}>看過專案的檔案和文件後，建議這條線需要哪些同事。你可以修改，按下接受之前什麼都不會變。</p>
      {gone && (
        <p ref={lateRef} role="alert" tabIndex={-1} className={styles.fallback}>
          這份提案已經在別的地方{view.status === "applied" ? "被接受並套用" : view.status === "rejected" ? "被退回" : "結束"}了，你在這裡的修改沒有用上。
        </p>
      )}
      <div className={ui.actions}>
        <button type="button" className={`${ui.btn} ${ui.primary}`} aria-disabled={running || starting || undefined} onClick={() => { if (!running) void start(); }}>
          {view && !running ? "再評估一次" : "開始評估"}
        </button>
        <p className={ui.hint} role="status">
          {running ? (offline ? "連不上伺服器，等它回來…" : (PHASES[view?.phase ?? "scan"] ?? "評估中…")) : null}
        </p>
        {message && <p className={ui.err} role="alert">{message}</p>}
      </div>
    </div>
  );
}

interface ReviewProps {
  project: string;
  proposalId: string;
  view: StaffingView;
  /** The proposal is no longer waiting (decided elsewhere): look at it again. */
  onGone: () => void;
}

function Review({ project, proposalId, view, onGone }: ReviewProps) {
  const { api } = useFactoryEnv();
  const state = useFactoryState();
  const lineup = useLineup();
  const toasts = useToasts();
  const panels = usePanels();
  const uid = useId();
  const nextKey = useRef(view.proposal!.seats.length);
  const [drafts, setDrafts] = useState<Draft[]>(() => view.proposal!.seats.map((seat, key) => ({ key, known: seat.kind === undefined, seat })));
  const [open, setOpen] = useState<ReadonlySet<number>>(new Set());
  const [seatErrors, setSeatErrors] = useState<SeatErrors>({});
  const [errors, setErrors] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  /** Where focus goes after the next render: moving or removing a card would drop it. */
  const [focus, setFocus] = useState<string | null>("title");
  const root = useRef<HTMLDivElement>(null);
  const mounted = useRef(false);

  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);

  useEffect(() => {
    if (!focus) return;
    root.current?.querySelector<HTMLElement>(`[data-focus="${focus}"]`)?.focus();
    setFocus(null);
  }, [focus]);

  /** The name of somebody in the project; with the id when two share a name. */
  const agentName = (id: string) => {
    const name = state.agents[id]?.display_name ?? id.toUpperCase();
    return Object.values(state.agents).some((a) => a.id !== id && a.display_name === name) ? `${name}（${id}）` : name;
  };
  const nameOf = (d: Draft) => (d.known ? agentName(d.seat.id) : d.seat.display_name?.trim() || "新同事");
  const ids = drafts.map((d) => d.seat.id);
  const away = [...new Set([...BUILTIN, ...Object.keys(state.agents)])].filter((id) => !ids.includes(id));
  const kindOf = (d: Draft) => (d.known ? (state.agents[d.seat.id]?.kind ?? (d.seat.id === "qa" ? "check" : "make")) : d.seat.kind) ?? "make";
  const leaving = lineup.seatsOf(lineup.defaultLine).filter((id) => !ids.includes(id));
  const full = drafts.length >= SEATS.max;

  /** Change the seats. What was wrong with the line as a whole may no longer be true. */
  function change(update: (list: Draft[]) => Draft[]) {
    setDrafts(update);
    setErrors([]);
  }

  const edit = (key: number, fields: Partial<ProposedSeat>) =>
    change((list) => list.map((d) => (d.key === key ? { ...d, seat: { ...d.seat, ...fields } } : d)));

  const toggle = (key: number) =>
    setOpen((set) => {
      const next = new Set(set);
      if (!next.delete(key)) next.add(key);
      return next;
    });

  function move(index: number, by: -1 | 1) {
    const to = index + by;
    if (to < 0 || to >= drafts.length) return;
    const next = [...drafts];
    [next[index], next[to]] = [next[to]!, next[index]!];
    change(() => next);
    setFocus(`${by < 0 ? "up" : "down"}-${drafts[index]!.key}`);
  }

  function remove(key: number) {
    change((list) => list.filter((d) => d.key !== key));
    setFocus("title");
  }

  function add(id: string | null) {
    if (full) return;
    const key = nextKey.current++;
    const seat: ProposedSeat = id
      ? { id, reason: "" }
      : { id: deriveAgentId("", [...ids, ...Object.keys(state.agents)]), reason: "", display_name: "", duty: "", kind: "make", look: "beret", prompt: "" };
    change((list) => [...list, { key, known: id !== null, seat }]);
    if (id) {
      setFocus(`up-${key}`);
    } else {
      setOpen((set) => new Set(set).add(key));
      setFocus(`name-${key}`);
    }
  }

  /** Put the server's messages at their seats; what belongs to none goes to the top. */
  function show(found: FieldError[], detail: string) {
    const bySeat: SeatErrors = {};
    const general: string[] = [];
    for (const { field, message } of found) {
      const at = /^seats\[(\d+)\](?:\.(\w+))?/.exec(field);
      const draft = at ? drafts[Number(at[1])] : undefined;
      if (draft) bySeat[draft.key] = { ...bySeat[draft.key], [at![2] ?? "id"]: message };
      else general.push(message);
    }
    const wrong = Object.keys(bySeat).length;
    setSeatErrors(bySeat);
    setErrors([...(general.length || wrong ? general : [detail]), ...(wrong ? [`有 ${wrong} 個座位要修改，問題寫在座位上。`] : [])]);
    setOpen((set) => new Set([...set, ...Object.keys(bySeat).map(Number)]));
    setFocus("errors");
  }

  async function decide(action: "accept" | "reject") {
    if (busy) return;
    setBusy(true);
    setErrors([]);
    setSeatErrors({});
    try {
      const proposal = { summary: view.proposal!.summary, seats: drafts.map((d) => d.seat) };
      const res = await api.decideStaffing(project, proposalId, action === "accept" ? { action, proposal } : { action });
      toasts.push(
        !res.decision_used
          ? { kind: "warning", text: res.status === "applied" ? "先前的接受已經生效，編制已經換了，這次的決定沒有用上。" : "先前已經退回了，這次的決定沒有用上。" }
          : action === "reject"
          ? { kind: "info", text: "提案已退回，編制沒有改變。" }
          : { kind: "success", text: res.effective === "next_task" ? "編制已接受，下一張任務開始時換上。" : "新編制已經上工。" },
      );
      if (mounted.current) panels.close();
    } catch (err) {
      if (!mounted.current) {
        toasts.push({ kind: "error", text: `提案沒有送出：${textOf(err)}` });
        return;
      }
      show(err instanceof ApiRequestError ? (err.errors as FieldError[]) : [], textOf(err));
      if (err instanceof ApiRequestError && err.status === 409) onGone();
    } finally {
      setBusy(false);
    }
  }

  return (
    <div ref={root} className={styles.review}>
      <div>
        <h3 className={styles.title} tabIndex={-1} data-focus="title">建議的編制（{drafts.length} 個座位）</h3>
        {view.proposal!.summary && <p className={styles.lead}>{view.proposal!.summary}</p>}
        {view.fallback && (
          <p className={styles.fallback}>模型沒有給出能用的提案，這是預設編制。你可以直接修改，或退回後再評估一次。</p>
        )}
      </div>
      {errors.length > 0 && (
        <div role="alert" tabIndex={-1} data-focus="errors" className={styles.errors}>
          {errors.map((m) => <p key={m} className={ui.err}>{m}</p>)}
        </div>
      )}
      <ol className={styles.seats} aria-label="建議的座位">
        {drafts.map((d, i) => {
          const name = nameOf(d);
          const wrong = seatErrors[d.key] ?? {};
          const look = (d.known ? state.agents[d.seat.id]?.look : d.seat.look) as Look | undefined;
          const expanded = open.has(d.key);
          const duty = d.known ? state.agents[d.seat.id]?.duty : d.seat.duty;
          return (
            <li key={d.key} className={styles.seat} data-new={!d.known || undefined} data-wrong={Object.keys(wrong).length > 0 || undefined}>
              <div className={styles.desk}><Avatar look={look ?? "cap"} color={agentColor(d.seat.id)} state="still" /></div>
              <div className={styles.about}>
                <p className={styles.name}>
                  <span>{i + 1}. {name}</span>
                  <span className={styles.badge}>{KIND_LABELS[kindOf(d)]}</span>
                  {!d.known && <span className={styles.badge} data-new>新同事</span>}
                </p>
                {duty && <p className={styles.duty}>{duty}</p>}
                {d.seat.reason && d.seat.reason !== duty && <p className={styles.reason}>{d.seat.reason}</p>}
              </div>
              <div className={styles.buttons}>
                <button type="button" className={`${ui.btn} ${ui.small}`} data-focus={`up-${d.key}`} aria-label={`${name} 往前`} aria-disabled={i === 0 || undefined} onClick={() => move(i, -1)}>↑</button>
                <button type="button" className={`${ui.btn} ${ui.small}`} data-focus={`down-${d.key}`} aria-label={`${name} 往後`} aria-disabled={i === drafts.length - 1 || undefined} onClick={() => move(i, 1)}>↓</button>
                <button type="button" className={`${ui.btn} ${ui.small}`} aria-expanded={expanded} aria-label={`修改 ${name}`} onClick={() => toggle(d.key)}>修改</button>
                <button type="button" className={`${ui.btn} ${ui.small} ${ui.danger}`} aria-label={`移除 ${name}`} onClick={() => remove(d.key)}>移除</button>
              </div>
              {!d.known && !expanded && d.seat.prompt && (
                // Always in sight: a model wrote it after reading the project's files.
                <div className={styles.prompt} tabIndex={0} role="group" aria-label={`給 ${name} 的指示`}>
                  <span>給他的指示（{Array.from(d.seat.prompt).length} 字）</span>
                  <p>{d.seat.prompt}</p>
                </div>
              )}
              {expanded && <SeatFields uid={`${uid}-${d.key}`} draft={d} errors={wrong} run={kindOf(d) === "run"} models={state.llm?.models ?? []} onEdit={(change) => edit(d.key, change)} />}
            </li>
          );
        })}
      </ol>
      <div className={ui.actions}>
        {away.map((id) => (
          <button key={id} type="button" className={`${ui.btn} ${ui.small}`} aria-disabled={full || undefined} onClick={() => add(id)}>
            加入 {agentName(id)}
          </button>
        ))}
        <button type="button" className={`${ui.btn} ${ui.small}`} aria-disabled={full || undefined} onClick={() => add(null)}>加一位新同事</button>
        <span className={ui.hint}>共 {SEATS.min}–{SEATS.max} 個座位</span>
      </div>
      {leaving.length > 0 && (
        <p className={ui.hint}>接受後，{leaving.map(agentName).join("、")} 會離開這條線到板凳，不會被刪除。</p>
      )}
      {drafts.length > 0 && !drafts.some((d) => kindOf(d) === "check") && (
        <p className={ui.hint}>這個編制沒有把關的同事，成品不會有人檢查。</p>
      )}
      <div className={ui.actions}>
        <button type="button" className={`${ui.btn} ${ui.primary}`} aria-disabled={busy || undefined} onClick={() => void decide("accept")}>接受這個編制</button>
        <button type="button" className={ui.btn} aria-disabled={busy || undefined} onClick={() => void decide("reject")}>退回</button>
        <p className={ui.hint} role="status">{busy ? "送出中…" : "先關掉也可以，提案會留著；還沒送出的修改不會保留。"}</p>
      </div>
    </div>
  );
}

interface SeatFieldsProps {
  uid: string;
  draft: Draft;
  errors: Record<string, string>;
  /** An execution seat calls no model. */
  run: boolean;
  models: Parameters<typeof llmOptions>[0];
  onEdit: (change: Partial<ProposedSeat>) => void;
}

function SeatFields({ uid, draft: { key, known: existing, seat }, errors, run, models, onEdit }: SeatFieldsProps) {
  const bind = (field: string) => ({
    "aria-invalid": errors[field] ? (true as const) : undefined,
    "aria-describedby": errors[field] ? `${uid}-${field}` : undefined,
  });
  const problem = (field: string) => errors[field] && <p id={`${uid}-${field}`} className={ui.err}>{errors[field]}</p>;
  const known = ["display_name", "duty", "id", "kind", "look", "prompt", "llm"];
  const model = run ? <p className={ui.hint}>執行站不呼叫模型，指令在「執行環境」設定。</p> : (
    <label className={ui.field}>
      <span>模型</span>
      <select className={ui.input} value={toSelectValue(seat.llm ?? null)} onChange={(e) => onEdit({ llm: fromSelectValue(e.target.value) ?? undefined })} {...bind("llm")}>
        {llmOptions(models, { withDefault: true }).map((o) => (
          <option key={o.value} value={o.value}>{existing && o.value === DEFAULT_VALUE ? "維持現在的設定" : o.label}</option>
        ))}
      </select>
      {problem("llm")}
    </label>
  );
  const others = Object.entries(errors).filter(([field]) => (existing ? field !== "llm" : !known.includes(field)));
  return (
    <div className={`${ui.form} ${styles.fields}`}>
      {!existing && (
        <>
          <label className={ui.field}>
            <span>名字（最多 {LIMITS.displayName} 字）</span>
            <input className={ui.input} data-focus={`name-${key}`} value={seat.display_name ?? ""} autoComplete="off" onChange={(e) => onEdit({ display_name: e.target.value })} {...bind("display_name")} />
            {problem("display_name")}
          </label>
          <label className={ui.field}>
            <span>負責什麼（最多 {LIMITS.duty} 字）</span>
            <input className={ui.input} value={seat.duty ?? ""} autoComplete="off" onChange={(e) => onEdit({ duty: e.target.value })} {...bind("duty")} />
            {problem("duty")}
          </label>
          <label className={ui.field}>
            <span>id（小寫英數字與 -）</span>
            <input className={ui.input} value={seat.id} autoComplete="off" spellCheck={false} onChange={(e) => onEdit({ id: e.target.value })} {...bind("id")} />
            {problem("id")}
          </label>
          <label className={ui.field}>
            <span>工作方式</span>
            <select className={ui.input} value={seat.kind} onChange={(e) => onEdit({ kind: e.target.value as "make" | "check" })} {...bind("kind")}>
              <option value="make">做事</option>
              <option value="check">把關（可以退件）</option>
            </select>
            {problem("kind")}
          </label>
          <label className={ui.field}>
            <span>造型</span>
            <select className={ui.input} value={seat.look} onChange={(e) => onEdit({ look: e.target.value as Look })} {...bind("look")}>
              {LOOKS.map((l) => <option key={l} value={l}>{LOOK_LABELS[l]}</option>)}
            </select>
            {problem("look")}
          </label>
        </>
      )}
      {model}
      {!existing && (
        <label className={`${ui.field} ${ui.wide}`}>
          <span>給他的指示（prompt，最多 {LIMITS.prompt} 字）</span>
          <textarea className={ui.input} value={seat.prompt ?? ""} onChange={(e) => onEdit({ prompt: e.target.value })} {...bind("prompt")} />
          {problem("prompt")}
        </label>
      )}
      {others.map(([field, message]) => <p key={field} className={`${ui.err} ${ui.wide}`}>{message}</p>)}
    </div>
  );
}
