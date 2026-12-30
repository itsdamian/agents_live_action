// One task in full (plan §11.7 "任務詳情"): overview with the approval controls, agent logs,
// deliverable downloads, each agent's output and the execution history (D20).
// Server text (logs, outputs, notes) is always rendered as text nodes.

import { useCallback, useEffect, useId, useRef, useState, type KeyboardEvent } from "react";
import { approvalLabel, priorityLabel, STATUS_LABELS } from "../../lib/approval";
import { commandLine, commandStatus, commandVerdict, durationText } from "../../lib/execution";
import { formatBytes, formatCost, formatTime } from "../../lib/format";
import { lineText } from "../../lib/lines";
import { logAgentName, synthesizeFromHistory, synthesizeTaskDetail } from "../../lib/taskDetail";
import { ApiRequestError } from "../../net/api";
import { useFactoryEnv, useFactoryState } from "../../state/FactoryProvider";
import ui from "../../styles/ui.module.css";
import type { SessionPerson, TaskDetailResponse, TaskRun } from "../../types/api";
import type { AgentView, PipelineView } from "../../types/events";
import { GateControls } from "../stage/GateControls";
import { LEAD_ID } from "../../lib/sessionLine";
import { CancelTask } from "./CancelTask";
import { useOptionalPanels } from "./PanelsContext";
import { useToasts } from "./Toasts";
import styles from "./TaskDetail.module.css";

export const TABS = [
  { id: "overview", label: "概況" },
  { id: "logs", label: "日誌" },
  { id: "files", label: "交付檔" },
  { id: "execution", label: "執行報告" },
  { id: "outputs", label: "各 agent 產出" },
  { id: "runs", label: "執行紀錄" },
] as const;
/** Only for the task of a session line. */
const TEAM_TAB = { id: "team", label: "分工" } as const;
type TabId = (typeof TABS)[number]["id"] | typeof TEAM_TAB.id;

const OUTCOME = { done: "完成", failed: "失敗" } as const;
const STEP_KIND = { station: "站", rework: "重做", gate: "閘門" } as const;

export interface TaskDetailProps {
  taskId: string;
  /** The task was cancelled and no longer exists. */
  onGone?: () => void;
}

export function TaskDetail({ taskId, onGone }: TaskDetailProps) {
  const env = useFactoryEnv();
  const state = useFactoryState();
  const [tab, setTab] = useState<TabId>("overview");
  const [people, setPeople] = useState<SessionPerson[]>([]);
  const [detail, setDetail] = useState<TaskDetailResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [gone, setGone] = useState(false);
  const seen = useRef(false); // it was there when the panel opened
  const [loading, setLoading] = useState(true);
  const toasts = useToasts();
  const [starting, setStarting] = useState(false);
  const [startError, setStartError] = useState<string | null>(null);
  const uid = useId();
  const tabRefs = useRef<Array<HTMLButtonElement | null>>([]);
  const project = env.projectId ?? state.projectId;
  const status = state.tasks[taskId]?.status;
  const replay = env.mode === "replay";

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      if (replay) {
        // The replay's own events first; a note that only the recorded note wall knows gets its summary.
        setDetail(synthesizeTaskDetail(state, taskId) ?? synthesizeFromHistory(await env.api.replayHistory(), taskId));
      } else if (project) {
        const found = await env.api.taskDetail(project, taskId);
        // The rest of the task can be read without them.
        setPeople(isSessionTask(found) ? await env.api.changes(project, taskId).then((c) => c.agents, () => []) : []);
        setDetail(found);
        seen.current = true;
      }
    } catch (err) {
      if (err instanceof ApiRequestError && err.status === 404 && seen.current) setGone(true);
      else setError(err instanceof ApiRequestError ? err.detail : "載入失敗，請再試一次。");
    } finally {
      setLoading(false);
    }
  }, [env.api, project, taskId, replay]);

  // Load on open, and again whenever the task moves to another status or one is cancelled.
  useEffect(() => {
    void load();
  }, [load, status, state.cancelled]);

  /** `POST .../start`: a pending task that AUTO_START_TASKS=off kept in the to-do tray joins the queue. */
  async function start() {
    if (!project) return;
    setStarting(true);
    setStartError(null);
    try {
      await env.api.start(project, taskId);
      toasts.push({ kind: "success", text: "已開始這張任務。" });
      await load();
    } catch (err) {
      setStartError(err instanceof ApiRequestError ? err.detail : "開始失敗，請再試一次。");
    } finally {
      setStarting(false);
    }
  }

  const tabs = detail && !replay && isSessionTask(detail) ? [TABS[0], TEAM_TAB, ...TABS.slice(1)] : TABS;
  function onTabKey(e: KeyboardEvent, index: number) {
    const next = e.key === "ArrowRight" ? index + 1 : e.key === "ArrowLeft" ? index - 1 : e.key === "Home" ? 0 : e.key === "End" ? tabs.length - 1 : null;
    if (next === null) return;
    e.preventDefault();
    const i = (next + tabs.length) % tabs.length;
    setTab(tabs[i]!.id);
    tabRefs.current[i]?.focus();
  }

  const gate = state.awaiting[taskId];
  const title = detail?.task.title ?? state.tasks[taskId]?.title ?? taskId;

  return (
    <div className={styles.detail} data-task={taskId}>
      <h2 className={styles.title}>{title}</h2>
      <div role="tablist" aria-label="任務詳情" className={styles.tabs}>
        {tabs.map((t, i) => (
          <button
            key={t.id}
            ref={(el) => { tabRefs.current[i] = el; }}
            type="button"
            role="tab"
            id={`${uid}-tab-${t.id}`}
            aria-selected={tab === t.id}
            aria-controls={`${uid}-panel-${t.id}`}
            tabIndex={tab === t.id ? 0 : -1}
            className={styles.tab}
            onClick={() => setTab(t.id)}
            onKeyDown={(e) => onTabKey(e, i)}
          >
            {t.label}
          </button>
        ))}
      </div>
      <div role="tabpanel" id={`${uid}-panel-${tab}`} aria-labelledby={`${uid}-tab-${tab}`} className={styles.panel} tabIndex={0}>
        {gone ? (
          <p className={ui.hint} role="status">這張任務已經不在了，可能是被取消了。</p>
        ) : error ? (
          <div role="alert">
            <p className={ui.err}>{error}</p>
            <button type="button" className={ui.btn} onClick={() => void load()}>重試</button>
          </div>
        ) : loading && !detail ? (
          <p className={ui.hint}>載入中…</p>
        ) : !detail ? (
          <p className={ui.hint}>找不到這張任務。</p>
        ) : (
          <>
            {tab === "overview" && <Overview detail={detail} lines={state.pipelines} replay={replay} gate={gate ? <GateControls gate={gate} /> : null} liveStatus={status} onStart={start} starting={starting} startError={startError} onCancelled={(gone) => (gone ? onGone?.() : void load())} />}
            {tab === "team" && <Team people={people} />}
            {tab === "logs" && <Logs detail={detail} agents={state.agents} />}
            {tab === "files" && <Files detail={detail} />}
            {tab === "execution" && <ExecutionReport runs={detail.runs} />}
            {tab === "outputs" && <Outputs detail={detail} />}
            {tab === "runs" && <Runs runs={detail.runs} />}
          </>
        )}
      </div>
    </div>
  );
}

function Overview({ detail, lines, replay, gate, liveStatus, onStart, starting, startError, onCancelled }: { detail: TaskDetailResponse; lines: readonly PipelineView[]; replay: boolean; gate: React.ReactNode; liveStatus: keyof typeof STATUS_LABELS | undefined; onStart: () => void; starting: boolean; startError: string | null; onCancelled: (gone: boolean) => void }) {
  const t = detail.task;
  const status = liveStatus ?? t.status;
  const panels = useOptionalPanels();
  const session = isSessionTask(detail);
  return (
    <div className={styles.overview}>
      <dl className={styles.facts}>
        <dt>狀態</dt><dd data-testid="detail-status">{STATUS_LABELS[status]}</dd>
        <dt>優先序</dt><dd>{priorityLabel(t.priority)}</dd>
        {(lines.length > 1 || t.pipeline_id) && (
          <>
            <dt>生產線</dt><dd data-testid="detail-line">{lineText(t, detail.runs, lines)}</dd>
          </>
        )}
        <dt>核准時機</dt><dd>{session ? "看過差異後" : approvalLabel(t.approval)}</dd>
        <dt>重做次數</dt><dd>{t.rework_count}</dd>
        <dt>用量</dt>
        <dd>{detail.usage.input_tokens} 輸入 / {detail.usage.output_tokens} 輸出 tokens，{formatCost(detail.usage.cost)}（{detail.usage.call_count} 次呼叫）</dd>
        <dt>建立</dt><dd>{formatTime(t.created_at)}</dd>
      </dl>
      {t.description !== "" && <p className={styles.desc}>{t.description}</p>}
      {replay && <p className={ui.hint}>回放模式沒有後端，這裡只顯示摘要。</p>}
      {!replay && detail.startable && status === "pending" && (
        <div className={styles.gate} aria-label="尚未開始">
          <p>這張任務還在待辦匣，伺服器設定了不自動開始（<code>AUTO_START_TASKS=false</code>）。設好模型、編制和執行環境之後再開始。</p>
          <button type="button" className={`${ui.btn} ${ui.primary}`} disabled={starting} onClick={onStart}>開始這張任務</button>
          {startError && <p className={ui.err} role="alert">{startError}</p>}
        </div>
      )}
      {!replay && status === "pending" && (
        <div className={ui.actions}>
          <CancelTask taskId={t.id} title={t.title} ranBefore={detail.runs.length > 0} onCancelled={onCancelled} />
        </div>
      )}
      {!replay && session && panels && !gate && (
        <div className={ui.actions}>
          <button type="button" className={ui.btn} onClick={() => panels.open({ kind: "changes", taskId: t.id })}>看差異</button>
        </div>
      )}
      {gate && (
        <div className={styles.gate} aria-label="核准">
          <p>這張在等你點頭：</p>
          {gate}
        </div>
      )}
      {detail.status_history.length > 0 && (
        <>
          <h3>狀態紀錄</h3>
          <ol className={styles.history}>
            {detail.status_history.map((h, i) => (
              <li key={i}>{formatTime(h.timestamp)}　{h.display_name ?? h.agent}　{h.status}</li>
            ))}
          </ol>
        </>
      )}
    </div>
  );
}

const isSessionTask = (detail: TaskDetailResponse) => detail.runs.some((r) => r.seats.some((s) => s.id === LEAD_ID));

const COMMANDS_KEPT = 200; // backend/core/session/changes.py
const PERSON_STATUS: Record<string, string> = { working: "工作中", done: "完成", failed: "失敗", stopped: "已停止" };

/** Who did what in the newest session, and what each of them cost. */
function Team({ people }: { people: SessionPerson[] }) {
  if (people.length === 0) return <p className={ui.hint}>還沒有分工紀錄。</p>;
  const total = people.reduce((sum, p) => sum + p.cost_usd, 0);
  return (
    <>
      <p className={ui.hint}>共 {people.length} 人，合計 {formatCost(total)}。工作中的費用在每一輪結束時更新。</p>
      <ul className={styles.list}>
        {people.map((p) => (
          <li key={p.id} className={styles.card} data-person={p.id}>
            <div className={styles.cardHead}>
              <b>{p.name}</b>
              {p.id === LEAD_ID ? <span>帶隊</span> : p.role !== "general-purpose" && <span>{p.role}</span>}
              <span>{PERSON_STATUS[p.status] ?? p.status}</span>
              <span>{formatCost(p.cost_usd)}</span>
              <span>{p.input_tokens + p.output_tokens} tokens</span>
            </div>
            {p.summary !== "" && <p className={styles.summary}>{p.summary}</p>}
            {p.commands.length > 0 && <Commands of={p} />}
          </li>
        ))}
      </ul>
    </>
  );
}

function Commands({ of: { name, commands } }: { of: SessionPerson }) {
  const turns = new Set(commands.map((c) => c.turn)).size > 1;
  return (
    <details className={styles.commands}>
      <summary>執行過的指令（{commands.length}）</summary>
      {commands.length >= COMMANDS_KEPT && <p className={ui.hint}>最多保留最後 {COMMANDS_KEPT} 個。</p>}
      <ol aria-label={`${name}執行過的指令`} tabIndex={0}>
        {commands.map((c, i) => (
          <li key={i}>{turns && <span>第 {c.turn} 輪</span>}<code>{c.command}</code></li>
        ))}
      </ol>
    </details>
  );
}

function Logs({ detail, agents }: { detail: TaskDetailResponse; agents: Record<string, AgentView> }) {
  if (detail.logs.length === 0) return <p className={ui.hint}>還沒有日誌。</p>;
  return (
    <ul className={styles.list}>
      {detail.logs.map((l) => (
        <li key={l.name} className={styles.card}>
          <div className={styles.cardHead}>
            <b>{l.display_name ?? logAgentName(agents, l.agent)}</b> <span>{l.status}</span> <span>{formatTime(l.timestamp)}</span> <span>{l.execution_time.toFixed(1)} 秒</span> <span>{formatBytes(l.size)}</span>
            <a href={l.content_url} target="_blank" rel="noopener noreferrer">原始檔</a>
          </div>
          <pre className={styles.pre}>{l.content}</pre>
        </li>
      ))}
    </ul>
  );
}

function Files({ detail }: { detail: TaskDetailResponse }) {
  if (detail.deliverables.length === 0) return <p className={ui.hint}>還沒有交付檔。</p>;
  return (
    <ul className={styles.list}>
      {detail.deliverables.map((f) => (
        <li key={f.name} className={styles.file}>
          <a href={f.download_url} download={f.name}>{f.name}</a>
          <span>{formatBytes(f.size)}</span>
        </li>
      ))}
    </ul>
  );
}

function Outputs({ detail }: { detail: TaskDetailResponse }) {
  if (detail.agent_outputs.length === 0) return <p className={ui.hint}>還沒有產出。</p>;
  return (
    <ul className={styles.list}>
      {detail.agent_outputs.map((o) => (
        <li key={o.station} className={styles.card}>
          <div className={styles.cardHead}><b>{o.display_name}</b></div>
          <pre className={styles.pre}>{o.content}</pre>
          {o.truncated && <p className={ui.hint}>內容太長，只顯示前 20,000 字。</p>}
        </li>
      ))}
    </ul>
  );
}

function Runs({ runs }: { runs: TaskRun[] }) {
  if (runs.length === 0) return <p className={ui.hint}>沒有執行紀錄。</p>;
  return (
    <ul className={styles.list}>
      {runs.map((r) => {
        const names = new Map(r.seats.map((s) => [s.id, s.display_name]));
        return (
          <li key={r.run_no} className={styles.card} data-run={r.run_no}>
            <div className={styles.cardHead}>
              <b>第 {r.run_no} 次</b>
              <span>{r.outcome ? OUTCOME[r.outcome] : "進行中"}</span>
              {r.imported && <span>（匯入的歷史）</span>}
              <span>重做 {r.rework_count} 次</span>
              <span>{formatCost(r.cost_usd)}</span>
              <span>{r.input_tokens + r.output_tokens} tokens</span>
            </div>
            <p className={ui.hint}>{formatTime(r.started_at)} → {formatTime(r.finished_at)}　座位：{r.seats.map((s) => s.display_name).join(" → ")}</p>
            {r.reason && <p className={ui.err}>{r.reason}</p>}
            {r.steps.length > 0 && (
              <ol className={styles.history}>
                {r.steps.map((s) => (
                  <li key={s.seq}>
                    {s.seq}. {STEP_KIND[s.kind]}　{names.get(s.station) ?? s.station}　{s.status}
                    {s.note ? `　${s.note}` : ""}　{formatTime(s.at)}
                  </li>
                ))}
              </ol>
            )}
          </li>
        );
      })}
    </ul>
  );
}

/** Every pass of an execution seat, newest run first: the commands, how each ended, and the full report. */
function ExecutionReport({ runs }: { runs: TaskRun[] }) {
  const withPasses = runs.filter((r) => (r.executions ?? []).length > 0);
  if (withPasses.length === 0) return <p className={ui.hint}>這張任務沒有經過執行站。</p>;
  return (
    <ul className={styles.list}>
      {withPasses.map((r) => {
        const names = new Map(r.seats.map((s) => [s.id, s.display_name]));
        return (
          <li key={r.run_no} className={styles.card} data-run={r.run_no}>
            <div className={styles.cardHead}><b>第 {r.run_no} 次</b></div>
            {(r.executions ?? []).map((x) => (
              <section key={`${x.station}-${x.seq}`} className={styles.pass} data-passed={x.passed} aria-label={`${names.get(x.station) ?? x.station} 第 ${x.seq} 次執行`}>
                <div className={styles.cardHead}>
                  <b>{names.get(x.station) ?? x.station}　第 {x.seq} 次執行</b>
                  <span className={x.passed ? styles.ok : styles.bad}>{x.passed ? "通過" : "沒通過"}</span>
                  <span>{formatTime(x.at)}</span>
                  {x.report_url ? (
                    <a href={x.report_url} target="_blank" rel="noopener noreferrer">完整報告</a>
                  ) : (
                    <span>沒有報告檔</span>
                  )}
                </div>
                {x.commands.length === 0 ? (
                  <p className={ui.hint}>這次沒有執行任何指令。</p>
                ) : (
                  <table className={styles.cmds}>
                    <thead>
                      <tr><th scope="col">指令</th><th scope="col">結果</th><th scope="col">耗時</th><th scope="col">備註</th></tr>
                    </thead>
                    <tbody>
                      {x.commands.map((c, i) => (
                        <tr key={i} data-verdict={commandVerdict(c)}>
                          <td><code>{commandLine(c)}</code></td>
                          <td>{commandStatus(c)}</td>
                          <td>{c.skipped_reason !== null ? "—" : durationText(c.duration_ms)}</td>
                          <td>
                            {c.suggested && <span className={styles.tag}>SWE 建議的</span>}
                            {!c.required && !c.suggested && <span className={styles.tag}>非必要</span>}
                            {c.truncated && <span className={styles.tag}>輸出已截斷</span>}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
              </section>
            ))}
          </li>
        );
      })}
    </ul>
  );
}
