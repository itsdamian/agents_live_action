// What the session of a task changed (specs/claude-session-lines, plan S12): the files with their diffs, the
// test and the cost, and the decision about it. What is in the files is only ever shown as text.

import { useCallback, useEffect, useId, useRef, useState, type FormEvent } from "react";
import { formatBytes, formatCost } from "../../lib/format";
import { ApiRequestError } from "../../net/api";
import { useFactoryEnv, useFactoryState } from "../../state/FactoryProvider";
import ui from "../../styles/ui.module.css";
import type { ChangedFile, NotePick, NoteProposal, TaskChanges } from "../../types/api";
import { NUMBER_FIELDS } from "../../lib/sessionLine";
import { ProposalText } from "./NotesPanel";
import { ConfirmDialog } from "./ConfirmDialog";
import styles from "./ChangesPanel.module.css";

const KIND = { added: "新增", modified: "修改", deleted: "刪除" } as const;
const TESTS = (passed: boolean | null) => (passed === null ? "沒有跑測試" : passed ? "通過" : "沒通過");
const NOTE_MAX = 300;
const BUDGET_MAX = NUMBER_FIELDS.budget_usd.max;
/** Diffs open by themselves when there are only a few. */
const OPEN_FILES = 3;

type LineKind = "add" | "del" | "at" | "same";
const kindOf = (line: string): LineKind => (line[0] === "+" ? "add" : line[0] === "-" ? "del" : line[0] === "@" ? "at" : "same");

/** Neighbouring lines of one kind as one block, so a long file stays a small page. */
export function diffBlocks(lines: readonly string[]): { kind: LineKind; text: string }[] {
  const out: { kind: LineKind; lines: string[] }[] = [];
  for (const line of lines) {
    const kind = kindOf(line);
    const last = out[out.length - 1];
    if (last?.kind === kind) last.lines.push(line);
    else out.push({ kind, lines: [line] });
  }
  return out.map((b) => ({ kind: b.kind, text: b.lines.join("\n") }));
}

export function ChangesPanel({ taskId }: { taskId: string }) {
  const env = useFactoryEnv();
  const state = useFactoryState();
  const project = env.projectId ?? state.projectId;
  const task = state.tasks[taskId];
  const waiting = state.awaiting[taskId] !== undefined;
  const [changes, setChanges] = useState<TaskChanges | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [refused, setRefused] = useState<{ text: string; conflicts: string[] } | null>(null);
  const [busy, setBusy] = useState(false);
  const [asking, setAsking] = useState<"abandon" | "undo" | null>(null);
  const [redo, setRedo] = useState(false);
  const [proposals, setProposals] = useState<NoteProposal[]>([]);
  const [picked, setPicked] = useState<Record<number, string>>({}); // by id, with the text to keep
  const [left, setLeft] = useState<string[]>([]); // notes that stay after an undo
  const statusRef = useRef<HTMLParagraphElement>(null);
  const asked = useRef(0);

  const load = useCallback(async () => {
    if (!project) return;
    const n = ++asked.current;
    try {
      const [found, notes] = await Promise.all([
        env.api.changes(project, taskId),
        waiting ? env.api.notes(project).catch(() => null) : null, // the changes can be decided about without them
      ]);
      if (n !== asked.current) return;
      const mine = notes?.proposals.filter((p) => p.task_id === taskId) ?? [];
      setProposals(mine);
      setPicked((old) => Object.fromEntries(Object.entries(old).filter(([id]) => mine.some((p) => p.id === Number(id) && !p.stale))));
      setChanges(found);
      setError(null);
    } catch (err) {
      if (n === asked.current) setError(err instanceof ApiRequestError ? err.detail : "載入失敗，請再試一次。");
    }
  }, [env.api, project, taskId, waiting]);

  // On open, and again whenever the task moves on or comes back to the user.
  useEffect(() => { void load(); }, [load, task?.status]);

  async function decide(work: () => Promise<unknown>) {
    setAsking(null);
    setBusy(true);
    setRefused(null);
    try {
      await work();
      setRedo(false);
      statusRef.current?.focus(); // the button that was pressed is about to go
    } catch (err) {
      setRefused(err instanceof ApiRequestError ? { text: err.detail, conflicts: err.conflicts } : { text: "送出失敗，請再試一次。", conflicts: [] });
    } finally {
      await load();
      setBusy(false);
    }
  }

  if (!project) return <p className={ui.hint}>還沒有連上專案。</p>;
  if (error && !changes) {
    return (
      <div role="alert">
        <p className={ui.err}>{error}</p>
        <button type="button" className={ui.btn} onClick={() => void load()}>重試</button>
      </div>
    );
  }
  if (!changes) return <p className={ui.hint}>載入中…</p>;

  const picks: NotePick[] = proposals.filter((p) => p.id in picked).map((p) => {
    const text = picked[p.id]!;
    return text === p.text ? { id: p.id } : { id: p.id, text };
  });
  const { files, state: where, revision } = changes;
  const over = ["done", "failed", "stopped"].includes(changes.status);
  const skipped = Object.entries(changes.skipped);
  const sum = (key: "added" | "removed") => files.reduce((n, f) => n + f[key], 0);
  const situation =
    waiting ? "等你決定：看過修改後，選擇可以、重做或放棄。"
    : where === "undone" ? "已復原，專案回到寫入前的內容。"
    : where === "applied" ? "這些修改已經寫入專案。"
    : over ? "這些修改沒有寫入專案。"
    : "session 還在工作。這裡是它上一輪的修改，做完會自動更新。";

  return (
    <div className={styles.changes} data-changes={taskId} aria-busy={busy || undefined}>
      <h3 className={styles.title}>{task?.title ?? taskId}</h3>
      <p ref={statusRef} tabIndex={-1} role="status" className={styles.situation} data-waiting={waiting || undefined}>{situation}</p>
      <dl className={styles.facts}>
        <div><dt>系統測試</dt><dd data-tests={changes.tests_passed ?? "none"}>{TESTS(changes.tests_passed)}</dd></div>
        <div><dt>花費／上限{state.forceMock && "（Mock，不收費）"}</dt><dd>{formatCost(changes.cost_usd)}／{formatCost(changes.budget_usd)}</dd></div>
        <div><dt>檔案</dt><dd>{files.length} 個　<ins>+{sum("added")}</ins> <del>−{sum("removed")}</del></dd></div>
      </dl>
      {changes.error && <p className={ui.err}>{changes.error}</p>}
      {error && <p className={ui.err} role="alert">{error}</p>}

      {changes.beside.length > 0 && (
        <section className={styles.beside} aria-label="另存的舊檔">
          <p>還原時，這些舊檔放不回原來的位置，所以另存在旁邊。請比對後自行搬回或刪除：</p>
          <ul>{changes.beside.map((name) => <li key={name}><code>{name}</code></li>)}</ul>
        </section>
      )}
      {left.length > 0 && (
        <section className={styles.beside} aria-label="留下的筆記">
          <p>復原不會移除專案筆記。這些筆記來自這張任務：</p>
          <ul>{left.map((text, i) => <li key={i}>{text}</li>)}</ul>
        </section>
      )}

      {files.length === 0 ? (
        <p className={ui.hint}>沒有修改任何檔案。</p>
      ) : (
        <ul className={styles.files} aria-label="修改的檔案">
          {files.map((f) => (
            <FileDiff key={`${changes.session_id}-${revision}-${f.path}`} file={f} kept={changes.kept} open={files.length <= OPEN_FILES}
              loadAll={async () => (await env.api.changes(project, taskId, f.path)).files[0]} />
          ))}
        </ul>
      )}
      {!changes.kept && files.length > 0 && <p className={ui.hint}>這張任務比較舊，只留下檔案清單，逐行差異已經清掉{where === "applied" && "，也不能再從這裡復原"}。</p>}
      {skipped.length > 0 && (
        <section className={styles.skipped} aria-label="沒有列入的檔案">
          <p>這些檔案不會寫入專案：</p>
          <ul>{skipped.map(([path, why]) => <li key={path}><code>{path}</code>　{why}</li>)}</ul>
        </section>
      )}

      {waiting && proposals.length > 0 && (
        <fieldset className={styles.proposals}>
          <legend>要記進專案筆記嗎？</legend>
          <p className={ui.hint}>勾選的會在寫入專案時一起存入，之後的任務都會讀到。沒勾的留在「專案筆記」等你決定。</p>
          {proposals.map((p) => (
            <div key={p.id} className={styles.proposal}>
              <label>
                <input type="checkbox" checked={p.id in picked} disabled={busy || p.stale}
                  onChange={(e) => setPicked(({ [p.id]: _, ...rest }) => (e.target.checked ? { ...rest, [p.id]: p.text } : rest))} />
                <span><ProposalText n={p} /></span>
              </label>
              {p.id in picked && p.action !== "delete" && (
                <textarea className={ui.input} aria-label="存入的內容" value={picked[p.id]} maxLength={NOTE_MAX} disabled={busy}
                  onChange={(e) => setPicked({ ...picked, [p.id]: e.target.value })} />
              )}
            </div>
          ))}
        </fieldset>
      )}
      {/* The text names the first five. */}
      {refused && (
        <div role="alert" className={styles.refused}>
          <p>{refused.text}</p>
          {refused.conflicts.length > 5 && <ul>{refused.conflicts.map((path) => <li key={path}><code>{path}</code></li>)}</ul>}
        </div>
      )}
      {waiting && !redo && (
        <div className={`${ui.actions} ${styles.decide}`}>
          <button type="button" className={`${ui.btn} ${ui.primary}`} disabled={busy}
            onClick={() => void decide(() => env.api.approve(project, taskId, { revision, ...(picks.length > 0 && { notes: picks }) }))}>可以，寫入專案</button>
          <button type="button" className={ui.btn} disabled={busy} onClick={() => setRedo(true)}>重做</button>
          <button type="button" className={`${ui.btn} ${ui.danger}`} disabled={busy} onClick={() => setAsking("abandon")}>放棄</button>
        </div>
      )}
      {waiting && redo && (
        <RedoForm budget={changes.budget_usd} busy={busy} onCancel={() => setRedo(false)}
          onSend={(note, budget) => void decide(() => env.api.reject(project, taskId, note, budget))} />
      )}
      {over && where === "applied" && changes.kept && (
        <div className={`${ui.actions} ${styles.decide}`}>
          <button type="button" className={ui.btn} disabled={busy} onClick={() => setAsking("undo")}>復原這些修改</button>
        </div>
      )}

      {asking === "abandon" && (
        <ConfirmDialog title="放棄這些修改？" confirmLabel="放棄" cancelLabel="先不要" onCancel={() => setAsking(null)}
          onConfirm={() => void decide(() => env.api.abandon(project, taskId))}>
          <p>專案不會有任何改變，任務標為失敗。已經花的費用不會退回。</p>
        </ConfirmDialog>
      )}
      {asking === "undo" && (
        <ConfirmDialog title="復原這些修改？" confirmLabel="復原" cancelLabel="先不要" onCancel={() => setAsking(null)}
          onConfirm={() => void decide(async () => setLeft((await env.api.undoChanges(project, taskId)).notes.map((n) => n.text)))}>
          <p>專案會回到寫入這張任務之前的內容。之後又被改過的檔案不會被蓋掉。</p>
        </ConfirmDialog>
      )}
    </div>
  );
}

function FileDiff({ file, kept, open: openFirst, loadAll }: { file: ChangedFile; kept: boolean; open: boolean; loadAll: () => Promise<ChangedFile | undefined> }) {
  const [open, setOpen] = useState(openFirst && kept);
  const [full, setFull] = useState<ChangedFile | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const id = useId();
  const shown = full ?? file;

  async function all() {
    setBusy(true);
    setError(null);
    try {
      setFull((await loadAll()) ?? null);
    } catch (err) {
      setError(err instanceof ApiRequestError ? err.detail : "載入失敗，請再試一次。");
    } finally {
      setBusy(false);
    }
  }

  const head = (
    <>
      <span className={styles.kind} data-kind={file.kind}>{KIND[file.kind]}</span>
      <span className={styles.path}>{file.path}</span>
      <span className={styles.count}><ins>+{file.added}</ins> <del>−{file.removed}</del></span>
    </>
  );
  return (
    <li className={styles.file} data-file={file.path}>
      {kept ? (
        <button type="button" className={styles.head} aria-expanded={open} aria-controls={id} onClick={() => setOpen(!open)}>{head}</button>
      ) : (
        <div className={styles.head}>{head}</div>
      )}
      {open && (
        <div id={id}>
          {shown.lines ? (
            <pre className={styles.diff} tabIndex={0} aria-label={`${file.path} 的差異`}>
              {diffBlocks(shown.lines).map((b, i) => <span key={i} data-line={b.kind}>{b.text}</span>)}
            </pre>
          ) : (
            <p className={styles.binary}>不是文字檔，不顯示內容（{formatBytes(file.old_size)} → {formatBytes(file.new_size)}）。</p>
          )}
          {shown.cut && (
            <button type="button" className={`${ui.btn} ${ui.small} ${styles.more}`} disabled={busy} onClick={() => void all()}>內容很長，顯示全部</button>
          )}
          {error && <p className={ui.err} role="alert">{error}</p>}
        </div>
      )}
    </li>
  );
}

function RedoForm({ budget, busy, onSend, onCancel }: { budget: number; busy: boolean; onSend: (note: string, budget?: number) => void; onCancel: () => void }) {
  const [note, setNote] = useState("");
  const [limit, setLimit] = useState(String(budget));
  const noteRef = useRef<HTMLTextAreaElement>(null);
  const errId = useId();
  useEffect(() => noteRef.current?.focus(), []);
  const value = Number(limit);
  const wrong = limit.trim() === "" || !Number.isFinite(value) || value < budget || value > BUDGET_MAX;

  function submit(e: FormEvent) {
    e.preventDefault();
    if (!wrong) onSend(note.trim(), value > budget ? value : undefined);
  }
  return (
    <form className={`${ui.form} ${styles.decide}`} aria-label="重做" noValidate onSubmit={submit}
      onKeyDown={(e) => { if (e.key === "Escape") { e.stopPropagation(); onCancel(); } }}>
      <label className={`${ui.field} ${ui.wide}`}>
        <span>哪裡要改？</span>
        <textarea ref={noteRef} className={ui.input} value={note} maxLength={2000} onChange={(e) => setNote(e.target.value)} />
      </label>
      <label className={ui.field}>
        <span>這張任務的費用上限（美元，只能提高）</span>
        <input className={ui.input} type="number" inputMode="decimal" min={budget} max={BUDGET_MAX} step="0.5" value={limit}
          aria-invalid={wrong || undefined} aria-describedby={wrong ? errId : undefined} onChange={(e) => setLimit(e.target.value)} />
        {wrong && <p id={errId} className={ui.err}>請填 {budget} 到 {BUDGET_MAX} 之間的數字。</p>}
      </label>
      <div className={`${ui.actions} ${ui.wide}`}>
        <button type="submit" className={`${ui.btn} ${ui.primary}`} disabled={busy || wrong}>送出重做</button>
        <button type="button" className={ui.btn} disabled={busy} onClick={onCancel}>取消</button>
      </div>
    </form>
  );
}
