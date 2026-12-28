// "匯入專案" (plan §8): bring in a folder below the import root or a public GitHub repo as a new
// project, wait for the server, then switch to it. The copy is read-only material for the agents;
// no task found in it is run.
//
// Progress is polled (`GET /api/imports/{id}`): it works whatever the WebSocket is doing, and it goes
// on when the panel is closed, ending in a toast.

import { useEffect, useId, useRef, useState, type FormEvent } from "react";
import { formatBytes } from "../../lib/format";
import { checkProjectId, checkSubPath, joinLocalPath, parseGithubUrl, suggestProjectId } from "../../lib/importRules";
import { ApiRequestError } from "../../net/api";
import { useFactoryEnv } from "../../state/FactoryProvider";
import ui from "../../styles/ui.module.css";
import type { ImportSource, ImportStats, LocalDirsResponse } from "../../types/api";
import { usePanels } from "./PanelsContext";
import { useToasts } from "./Toasts";

export const POLL_MS = 700;
const wait = (ms: number) => new Promise((r) => setTimeout(r, ms));

type Field = "path" | "url" | "id";

function doneText(id: string, stats: ImportStats | null): string {
  if (!stats) return `專案「${id}」匯入完成。`;
  const skipped = Object.values(stats.skipped).reduce((a, b) => a + b, 0);
  return `專案「${id}」匯入完成：${stats.files} 個檔案，${formatBytes(stats.bytes)}${skipped ? `，略過 ${skipped} 項` : ""}。`;
}

export function ImportPanel() {
  const env = useFactoryEnv();
  const toasts = useToasts();
  const panels = usePanels();
  const uid = useId();
  const [local, setLocal] = useState<LocalDirsResponse | null>(null);
  const [kind, setKind] = useState<"local" | "github">("github");
  const [dir, setDir] = useState("");
  const [sub, setSub] = useState("");
  const [url, setUrl] = useState("");
  const [ref, setRef] = useState("");
  const [typedId, setTypedId] = useState<string | null>(null);
  const [error, setError] = useState<{ field: Field | null; text: string } | null>(null);
  const [progress, setProgress] = useState<string | null>(null);
  const [focusId, setFocusId] = useState(false);
  const shown = useRef(false);
  const submitRef = useRef<HTMLButtonElement>(null);
  const inputs = { path: useRef<HTMLInputElement>(null), url: useRef<HTMLInputElement>(null), id: useRef<HTMLInputElement>(null) };
  const replay = env.mode === "replay";

  useEffect(() => {
    shown.current = true;
    return () => { shown.current = false; };
  }, []);

  // After a taken id: once its field is unlocked again.
  useEffect(() => {
    if (!focusId || progress) return;
    inputs.id.current?.focus();
    setFocusId(false);
  }, [focusId, progress]);

  useEffect(() => {
    if (replay) return;
    let cancelled = false;
    env.api.localDirs().then(
      (res) => {
        if (cancelled) return;
        setLocal(res);
        if (res.dirs.length > 0) {
          setDir(res.dirs[0]!);
          setKind("local");
        }
      },
      () => { if (!cancelled) setLocal({ enabled: false, dirs: [] }); },
    );
    return () => { cancelled = true; };
  }, [env.api, replay]);

  if (replay) return <p className={ui.hint}>回放模式沒有後端，不能匯入專案。</p>;
  if (!local) return <p className={ui.hint}>載入中…</p>;

  const parsed = parseGithubUrl(url.trim(), ref.trim());
  const name = kind === "local" ? joinLocalPath(dir, sub).split("/").pop()! : "error" in parsed ? "" : parsed.repo;
  const id = typedId ?? suggestProjectId(name);

  function refuse(field: Field, text: string) {
    setError({ field, text });
    inputs[field].current?.focus();
  }

  /** Ask until the import is over. A lost connection is waited out; the import itself goes on. */
  async function follow(importId: string) {
    for (;;) {
      try {
        const res = await env.api.importStatus(importId);
        if (res.status === "done" || res.status === "failed") return res;
        setProgress(res.status === "queued" ? "排隊中…" : "匯入中…");
      } catch (err) {
        if (err instanceof ApiRequestError && err.status >= 400 && err.status < 500) throw err;
        setProgress("連不上伺服器，等它回來…");
      }
      await wait(POLL_MS);
    }
  }

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (progress) return;
    let source: ImportSource;
    if (kind === "local") {
      const bad = checkSubPath(sub);
      if (bad) return refuse("path", bad);
      source = { type: "local", path: joinLocalPath(dir, sub) };
    } else {
      if ("error" in parsed) return refuse("url", parsed.error);
      source = { type: "github", url: `https://github.com/${parsed.owner}/${parsed.repo}`, ...(parsed.ref ? { ref: parsed.ref } : {}) };
    }
    const badId = checkProjectId(id);
    if (badId) return refuse("id", badId);
    setError(null);
    setProgress("送出中…");
    // The other controls are locked now; focus on a locked one would fall out of the panel.
    submitRef.current?.focus();
    try {
      const { import_id } = await env.api.startImport({ project_id: id, source });
      const res = await follow(import_id);
      if (res.status === "failed") throw new ApiRequestError(0, res.error ?? "匯入失敗。");
      await env.refreshProjects();
      if (shown.current) {
        toasts.push({ kind: "success", text: doneText(id, res.stats), action: { label: "評估編制", onClick: () => panels.open({ kind: "staffing" }) }, ttlMs: 15_000 });
        env.selectProject(id);
        panels.close();
      } else {
        toasts.push({ kind: "success", text: doneText(id, res.stats), action: { label: "切換過去", onClick: () => env.selectProject(id) }, ttlMs: 15_000 });
      }
    } catch (err) {
      const text = err instanceof ApiRequestError ? err.detail : "匯入失敗，請再試一次。";
      const taken = err instanceof ApiRequestError && err.status === 409;
      setError({ field: taken ? "id" : null, text });
      setFocusId(taken && document.activeElement === submitRef.current);
      if (!shown.current) toasts.push({ kind: "error", text: `專案「${id}」沒有匯入：${text}` });
    } finally {
      setProgress(null);
    }
  }

  const invalid = (field: Field) => (error?.field === field ? true : undefined);
  const busy = progress !== null;
  return (
    <form className={ui.form} onSubmit={submit} onChange={() => setError(null)} noValidate aria-label="匯入專案">
      <fieldset className={`${ui.fieldset} ${ui.wide}`} disabled={busy}>
        <legend className={ui.legend}>來源</legend>
        <div className={ui.radios}>
          <label>
            <input type="radio" name={`${uid}-kind`} checked={kind === "local"} disabled={local.dirs.length === 0} onChange={() => setKind("local")} /> 本機資料夾
          </label>
          <label>
            <input type="radio" name={`${uid}-kind`} checked={kind === "github"} onChange={() => setKind("github")} /> GitHub 公開 repo
          </label>
        </div>
        {local.dirs.length === 0 && (
          <p className={ui.hint}>
            {local.enabled ? "匯入資料夾是空的。把程式碼放進專案目錄的 imports/ 再打開這裡，" : "還沒有設定本機匯入的資料夾，"}
            或在 .env 用 IMPORT_ROOT 指定其他資料夾後重新啟動。
          </p>
        )}
      </fieldset>
      {kind === "local" ? (
        <>
          <label className={ui.field}>
            <span>資料夾</span>
            <select className={ui.input} value={dir} disabled={busy} onChange={(e) => setDir(e.target.value)}>
              {local.dirs.map((d) => <option key={d} value={d}>{d}</option>)}
            </select>
          </label>
          <label className={ui.field}>
            <span>裡面的子路徑（選填）</span>
            <input ref={inputs.path} className={ui.input} value={sub} disabled={busy} onChange={(e) => setSub(e.target.value)} placeholder="packages/web" autoComplete="off" spellCheck={false} aria-invalid={invalid("path")} />
          </label>
        </>
      ) : (
        <>
          <label className={ui.field}>
            <span>網址</span>
            <input ref={inputs.url} type="url" className={ui.input} value={url} disabled={busy} onChange={(e) => setUrl(e.target.value)} placeholder="https://github.com/octocat/Hello-World" autoComplete="off" spellCheck={false} aria-invalid={invalid("url")} />
          </label>
          <label className={ui.field}>
            <span>分支或標籤（選填）</span>
            <input className={ui.input} value={ref} disabled={busy} onChange={(e) => setRef(e.target.value)} placeholder="預設分支" autoComplete="off" spellCheck={false} />
          </label>
        </>
      )}
      <label className={ui.field}>
        <span>專案 id</span>
        <input ref={inputs.id} className={ui.input} value={id} disabled={busy} onChange={(e) => setTypedId(e.target.value)} placeholder="my-project" autoComplete="off" spellCheck={false} aria-invalid={invalid("id")} />
      </label>
      <p className={`${ui.hint} ${ui.wide}`}>
        只複製一份，原本的檔案不會動。.env、.git、node_modules 等不會匯入；上限 50 MB、5000 個檔案，超過 2 MB 的單一檔案會略過。
      </p>
      <div className={`${ui.actions} ${ui.wide}`}>
        <button ref={submitRef} type="submit" className={`${ui.btn} ${ui.primary}`} aria-disabled={busy || undefined}>開始匯入</button>
        <p className={ui.hint} role="status">{progress}</p>
        {error && <p className={ui.err} role="alert">{error.text}</p>}
      </div>
    </form>
  );
}
