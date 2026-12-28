// "執行環境": the project's execution-station settings (execution-station plan E5): switch, template,
// image (only the allowlist), the command list and the fixed limits. Saving replaces the whole
// settings object (`PUT /execution`): 200 applies now, 202 after the task in flight, 422 lists the
// fields at fault, 409 says why writing is not possible.
//
// "設定對象" (plan 10.2a E-c4): with run agents on the roster, the same form edits either the project
// default (master switch + the values every run agent follows) or one run agent's own settings
// (`PUT /agents/{id}/execution`; null = follow the default again). An agent has no switch of its own.

import { useEffect, useId, useState, type FormEvent } from "react";
import { ApiRequestError } from "../../net/api";
import { useFactoryEnv, useFactoryState } from "../../state/FactoryProvider";
import { argvText, parseArgv, tokenize } from "../../lib/argv";
import ui from "../../styles/ui.module.css";
import type {
  AgentExecutionSettings,
  AgentExecutionView,
  Effective,
  ExecutionCommandSetting,
  ExecutionOverview,
  ExecutionSettingsView,
  ExecutionTemplate,
} from "../../types/api";
import type { RunnerStatus } from "../../types/events";
import styles from "./ExecutionPanel.module.css";

/** Limits the server enforces (core/execution/settings.py), shown read-only. */
export const EXECUTION_LIMITS = { commands: 10, commandTimeoutS: 600, totalTimeoutS: 1200 } as const;

/** What the sandbox always is, whatever the settings say (runner/sandbox.py). */
export const SANDBOX_FACTS = [
  "沒有網路",
  "唯讀根目錄，只有工作區與 /tmp 可寫",
  "記憶體上限 1 GB、最多 256 個程序",
  "工作區上限 20 MB",
  "不帶任何金鑰或專案以外的檔案",
] as const;

export { argvText, parseArgv };

export function runnerText(r: RunnerStatus | null): { text: string; tone: "ok" | "bad" | "info" } {
  if (r === null) return { text: "還不知道 runner 的狀態。", tone: "info" };
  if (r.mode === "off") return { text: "runner 沒有啟用（RUNNER_MODE=off）。要用執行站，請用 compose.runner.yml 啟動。", tone: "bad" };
  if (r.mode === "fake") return { text: "假 runner（示範用）：不會真的執行指令，結果是固定的。", tone: "info" };
  return r.ok ? { text: "runner 正常。", tone: "ok" } : { text: "runner 目前連不上或 Docker 不可用。", tone: "bad" };
}

/** Same settings, whatever the key order (the server's dump and the form build their objects differently). */
export function sameSettings(a: ExecutionSettingsView, b: ExecutionSettingsView): boolean {
  const norm = (v: unknown): unknown =>
    Array.isArray(v) ? v.map(norm) : v && typeof v === "object" ? Object.fromEntries(Object.entries(v).sort(([x], [y]) => (x < y ? -1 : 1)).map(([k, x]) => [k, norm(x)])) : v;
  return JSON.stringify(norm(a)) === JSON.stringify(norm(b));
}

const EMPTY: ExecutionSettingsView = {
  enabled: false, template: null, image: "", env: {}, commands: [], total_timeout_s: 300, exclude: [], suggest_allow: [], max_suggested: 3,
};

const blankCommand = (): ExecutionCommandSetting => ({ argv: [], required: true, timeout_s: 120, fail_on_output: false });

interface Row extends ExecutionCommandSetting {
  /** The argv as typed (kept apart so typing a trailing space does not vanish). */
  text: string;
}
const toRows = (cs: ExecutionCommandSetting[]): Row[] => cs.map((c) => ({ ...c, text: argvText(c.argv) }));

const TEMPLATE_LABELS: Record<string, string> = {
  go: "Go", java: "Java（Maven）", python: "Python", typescript: "TypeScript（Node）", node: "JavaScript（Node）",
  rust: "Rust", cpp: "C++（CMake）", php: "PHP", csharp: "C#（.NET）", ruby: "Ruby",
};

/** The server's templates, plus the one in use when the server does not list it. */
function templateNames(templates: ExecutionTemplate[], current: string | null): string[] {
  const names = templates.map((t) => t.name);
  return current && !names.includes(current) ? [current, ...names] : names;
}

/** The project default in the target menu. */
const PROJECT = "";

/** What an agent sends: the master switch is the project's, so it is left out. */
export function withoutSwitch(s: ExecutionSettingsView): AgentExecutionSettings {
  const { enabled: _enabled, ...rest } = s;
  return rest;
}

type Saved = { effective: Effective; reset: boolean } | null;

export function ExecutionPanel() {
  const env = useFactoryEnv();
  const state = useFactoryState();
  const project = env.projectId ?? state.projectId;
  const uid = useId();
  const id = (n: string) => `${uid}-${n}`;

  const [overview, setOverview] = useState<ExecutionOverview | null>(null);
  const [templates, setTemplates] = useState<ExecutionTemplate[]>([]);
  const [draft, setDraft] = useState<ExecutionSettingsView>(EMPTY);
  const [rows, setRows] = useState<Row[]>([]);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<{ detail: string; lines: string[] } | null>(null);
  const [saved, setSaved] = useState<Saved>(null);
  const [target, setTarget] = useState<string>(PROJECT);
  const [agentView, setAgentView] = useState<AgentExecutionView | null>(null);

  function load(s: ExecutionSettingsView) {
    setDraft(s);
    setRows(toRows(s.commands));
  }
  function adopt(o: ExecutionOverview) {
    setOverview(o);
    load(o.settings);
  }
  function adoptAgent(v: AgentExecutionView) {
    setAgentView(v);
    load(v.effective_settings);
    // The target menu says "跟預設" / "自訂": keep it in step without asking the server again.
    setOverview((o) => o && { ...o, run_agents: o.run_agents?.map((a) => (a.id === v.agent_id ? { ...a, follows_default: v.follows_default } : a)) });
  }

  async function chooseTarget(next: string) {
    setTarget(next);
    setError(null);
    setSaved(null);
    setAgentView(null);
    if (next === PROJECT) {
      if (overview) load(overview.settings);
      return;
    }
    if (!project) return;
    try {
      const v = await env.api.agentExecution(project, next);
      adoptAgent(v);
    } catch (err) {
      setError({ detail: err instanceof ApiRequestError ? err.detail : "載入失敗，請再試一次。", lines: [] });
    }
  }

  useEffect(() => {
    if (env.mode !== "live" || !project) return;
    let cancelled = false;
    Promise.all([env.api.execution(project), env.api.executionTemplates().catch(() => ({ templates: [] as ExecutionTemplate[] }))])
      .then(([o, t]) => {
        if (cancelled) return;
        adopt(o);
        setTemplates(t.templates);
      })
      .catch((err) => {
        if (!cancelled) setLoadError(err instanceof ApiRequestError ? err.detail : "載入失敗，請再試一次。");
      });
    return () => {
      cancelled = true;
    };
  }, [env.api, env.mode, project]);

  if (env.mode === "replay") return <p className={ui.hint}>回放模式沒有後端，這裡不能設定執行環境。</p>;
  if (loadError) return <p className={ui.err} role="alert">{loadError}</p>;
  if (!overview) return <p className={ui.hint}>載入中…</p>;

  const runAgents = overview.run_agents ?? [];
  const isAgent = target !== PROJECT;
  const agent = runAgents.find((a) => a.id === target);
  // The settings the form started from (what the server holds for the chosen target).
  const held = isAgent ? agentView?.effective_settings ?? null : overview.settings;
  const runner = state.runner ?? overview.runner;
  const status = runnerText(runner);
  const runnerOff = runner.mode === "off";
  const edit = (patch: Partial<ExecutionSettingsView>) => {
    setDraft((d) => ({ ...d, ...patch }));
    setSaved(null);
  };
  const editRow = (i: number, patch: Partial<Row>) => {
    setRows((rs) => rs.map((r, k) => (k === i ? { ...r, ...patch } : r)));
    setSaved(null);
  };
  // Edits not yet saved: what the form would send differs from what the server holds.
  const dirty = held !== null && !sameSettings(collect(), held);
  const images = draft.image && !overview.images.includes(draft.image) ? [draft.image, ...overview.images] : overview.images;

  function pickTemplate(name: string) {
    const t = templates.find((x) => x.name === name);
    if (!t) {
      edit({ template: name === "" ? null : name });
      return;
    }
    // A template brings its image, commands and limits; the switch stays as it is.
    // (`name` is the template's key in the list, not a setting: the server refuses extra fields.)
    const { name: _name, ...settings } = t;
    setDraft((d) => ({ ...settings, enabled: d.enabled }));
    setRows(toRows(t.commands));
    setSaved(null);
  }

  function collect(): ExecutionSettingsView {
    return { ...draft, commands: rows.map(({ text, ...c }) => ({ ...c, argv: parseArgv(text) })) };
  }

  async function save(e: FormEvent) {
    e.preventDefault();
    setError(null);
    setSaved(null);
    const body = collect();
    const local: string[] = [];
    rows.forEach((r, i) => {
      const { error } = tokenize(r.text);
      if (error) local.push(`第 ${i + 1} 個指令：${error}`);
    });
    if (rows.some((r) => tokenize(r.text).argv.length === 0 && tokenize(r.text).error === null)) local.push("每個指令都要寫內容，或刪掉空的那一列。");
    // An agent's own settings are always checked as if switched on (the server does the same).
    if (isAgent && !body.image) local.push("要選一個映像檔。");
    else if (body.enabled && !body.image) local.push("啟用時要選一個映像檔。");
    if (isAgent && !body.commands.some((c) => c.required)) local.push("至少要有一個「必要」的指令。");
    else if (body.enabled && !body.commands.some((c) => c.required)) local.push("啟用時至少要有一個「必要」的指令。");
    if (local.length > 0) {
      setError({ detail: "設定還不能儲存：", lines: local });
      return;
    }
    if (!project) return;
    await write(async () => {
      if (isAgent) {
        const res = await env.api.putAgentExecution(project, target, withoutSwitch(body));
        adoptAgent(res);
        return res.effective;
      }
      const res = await env.api.putExecution(project, body);
      adopt(res);
      return res.effective;
    }, false);
  }

  /** The agent drops its own settings and follows the project default again. */
  async function resetToDefault() {
    if (!project || !isAgent) return;
    setError(null);
    setSaved(null);
    await write(async () => {
      const res = await env.api.putAgentExecution(project, target, null);
      adoptAgent(res);
      return res.effective;
    }, true);
  }

  async function write(call: () => Promise<Effective>, reset: boolean) {
    setSaving(true);
    try {
      setSaved({ effective: await call(), reset });
    } catch (err) {
      if (err instanceof ApiRequestError) {
        const lines = err.errors
          .map((x) => (typeof x === "string" ? x : typeof x === "object" && x !== null && "message" in x ? `${"field" in x ? `${String((x as { field: unknown }).field)}：` : ""}${String((x as { message: unknown }).message)}` : null))
          .filter((x): x is string => x !== null && x !== "");
        setError({ detail: err.detail, lines });
      } else {
        setError({ detail: "儲存失敗，請再試一次。", lines: [] });
      }
    } finally {
      setSaving(false);
    }
  }

  const envEntries = Object.entries(draft.env);
  return (
    <form className={ui.form} onSubmit={save} noValidate aria-label="執行環境">
      <p className={`${styles.runner} ${ui.wide}`} data-tone={status.tone} data-testid="runner-status" role="status">
        {status.text}
      </p>
      {runAgents.length > 0 && (
        <div className={`${styles.target} ${ui.wide}`}>
          <label className={ui.field}>
            <span>設定對象</span>
            <select className={ui.input} value={target} disabled={saving} onChange={(e) => void chooseTarget(e.target.value)}>
              <option value={PROJECT}>專案預設（總開關與預設值）</option>
              {runAgents.map((a) => (
                <option key={a.id} value={a.id}>{`${a.display_name}（${a.follows_default ? "跟預設" : "自訂"}）`}</option>
              ))}
            </select>
          </label>
          {!isAgent && <p className={ui.hint}>執行 agent 沒有自訂時都用這份設定；自訂了的不受影響。換對象時，沒儲存的變更會丟掉。</p>}
          {isAgent && agentView && (
            <div className={styles.follow} data-follows={agentView.follows_default ? "default" : "own"}>
              <p data-testid="agent-follows" role="status">
                {agentView.follows_default
                  ? `「${agent?.display_name ?? target}」目前跟專案預設。在下面改了再儲存，就變成它自己的設定。`
                  : `「${agent?.display_name ?? target}」用自己的設定。`}
              </p>
              {!agentView.follows_default && (
                <button type="button" className={`${ui.btn} ${ui.small}`} disabled={saving} onClick={() => void resetToDefault()}>
                  回到跟專案預設
                </button>
              )}
            </div>
          )}
        </div>
      )}
      {isAgent ? (
        <p className={`${ui.hint} ${ui.wide}`}>
          總開關在「專案預設」；專案的執行站目前{overview.settings.enabled ? "開著" : "關著"}。
        </p>
      ) : (
        <>
          <label className={`${styles.check} ${ui.wide}`}>
            <input type="checkbox" checked={draft.enabled} disabled={runnerOff && !draft.enabled} onChange={(e) => edit({ enabled: e.target.checked })} />
            啟用執行站（讓 agent 寫的程式碼在沙盒裡建置與測試）
          </label>
          {runnerOff && !draft.enabled && <p className={`${ui.hint} ${ui.wide}`}>runner 沒有啟用，所以現在不能打開這個開關。</p>}
        </>
      )}

      <label className={ui.field}>
        <span>範本</span>
        <select className={ui.input} value={draft.template ?? ""} onChange={(e) => pickTemplate(e.target.value)}>
          <option value="">自訂</option>
          {templateNames(templates, draft.template).map((n) => <option key={n} value={n}>{TEMPLATE_LABELS[n] ?? n}</option>)}
        </select>
      </label>
      <label className={ui.field}>
        <span>映像檔（只列允許清單）</span>
        <select className={ui.input} value={draft.image} onChange={(e) => edit({ image: e.target.value })}>
          <option value="">（未選）</option>
          {images.map((i) => (
            <option key={i} value={i}>{overview.images.includes(i) ? i : `${i}（不在允許清單）`}</option>
          ))}
        </select>
      </label>

      <fieldset className={`${ui.fieldset} ${ui.wide}`}>
        <legend className={ui.legend}>指令（照順序執行，每個指令一列）</legend>
        <ol className={styles.cmds}>
          {rows.map((r, i) => (
            <li key={i} className={styles.cmd}>
              <input
                className={ui.input}
                aria-label={`第 ${i + 1} 個指令`}
                aria-invalid={tokenize(r.text).error ? true : undefined}
                aria-describedby={tokenize(r.text).error ? id(`cmd-${i}-err`) : undefined}
                value={r.text}
                placeholder="go build ./..."
                autoComplete="off"
                onChange={(e) => editRow(i, { text: e.target.value })}
              />
              <label className={styles.small}>
                <input type="checkbox" checked={r.required} onChange={(e) => editRow(i, { required: e.target.checked })} /> 必要
              </label>
              <label className={styles.small}>
                <input type="checkbox" checked={r.fail_on_output} onChange={(e) => editRow(i, { fail_on_output: e.target.checked })} /> 有輸出就算失敗
              </label>
              <label className={styles.small}>
                逾時（秒）
                <input className={`${ui.input} ${styles.num}`} type="number" min={1} max={EXECUTION_LIMITS.commandTimeoutS} aria-label={`第 ${i + 1} 個指令的逾時秒數`} value={r.timeout_s} onChange={(e) => editRow(i, { timeout_s: Number(e.target.value) })} />
              </label>
              <button type="button" className={`${ui.btn} ${ui.small}`} aria-label={`刪除第 ${i + 1} 個指令`} onClick={() => { setRows((rs) => rs.filter((_, k) => k !== i)); setSaved(null); }}>
                刪除
              </button>
              {tokenize(r.text).error && (
                <p id={id(`cmd-${i}-err`)} className={styles.rowErr}>{tokenize(r.text).error}</p>
              )}
            </li>
          ))}
        </ol>
        {rows.length === 0 && <p className={ui.hint}>還沒有指令。選一個範本，或自己加。</p>}
        <button type="button" className={ui.btn} disabled={rows.length >= EXECUTION_LIMITS.commands} onClick={() => { setRows((rs) => [...rs, { ...blankCommand(), text: "" }]); setSaved(null); }}>
          新增指令
        </button>
        <p className={ui.hint}>指令以空白切開；參數裡有空白時用引號包起來（"…" 或 '…'）。不會經過 shell，所以 $變數、萬用字元和管線都不會展開。</p>
      </fieldset>

      <label className={ui.field}>
        <span>全部指令的總逾時（秒）</span>
        <input id={id("total")} className={ui.input} type="number" min={1} max={EXECUTION_LIMITS.totalTimeoutS} value={draft.total_timeout_s} onChange={(e) => edit({ total_timeout_s: Number(e.target.value) })} />
      </label>

      <section className={`${styles.limits} ${ui.wide}`} aria-label="上限（唯讀）">
        <h3>上限（唯讀）</h3>
        <ul>
          <li>指令最多 {EXECUTION_LIMITS.commands} 個</li>
          <li>單一指令逾時最多 {EXECUTION_LIMITS.commandTimeoutS} 秒；總逾時最多 {EXECUTION_LIMITS.totalTimeoutS} 秒</li>
          {SANDBOX_FACTS.map((f) => (
            <li key={f}>{f}</li>
          ))}
          {envEntries.length > 0 && <li>環境變數：{envEntries.map(([k, v]) => `${k}=${v}`).join("、")}</li>}
          {draft.suggest_allow.length > 0 && <li>SWE 可建議再跑的程式：{draft.suggest_allow.join("、")}（最多 {draft.max_suggested} 個）</li>}
        </ul>
      </section>

      <div className={`${ui.actions} ${ui.wide}`}>
        <button type="submit" className={`${ui.btn} ${ui.primary}`} disabled={saving || (isAgent && agentView === null)}>儲存</button>
        {dirty && saved === null && <p className={styles.dirty} data-testid="unsaved" role="status">有尚未儲存的變更</p>}
        {saved?.effective === "now" && <p role="status">{saved.reset ? "已回到跟專案預設，" : "已儲存，"}立即生效。</p>}
        {saved?.effective === "next_task" && (
          <p role="status" data-testid="effective-next-task">{saved.reset ? "已回到跟專案預設，" : "已儲存，"}目前這張任務結束後生效。</p>
        )}
        {error && (
          <div role="alert">
            <p className={ui.err}>{error.detail}</p>
            {error.lines.map((l) => (
              <p key={l} className={ui.err}>{l}</p>
            ))}
          </div>
        )}
      </div>
    </form>
  );
}
