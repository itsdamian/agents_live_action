// The project notes (specs/claude-session-lines, plan S14): what every session of the project reads at its
// start, and what the leads propose to add. Nothing a lead proposes counts before the user takes it.

import { useCallback, useEffect, useId, useRef, useState, type FormEvent } from "react";
import { taskLabel } from "../../lib/notePath";
import { ApiRequestError } from "../../net/api";
import { useFactoryEnv, useFactoryState } from "../../state/FactoryProvider";
import ui from "../../styles/ui.module.css";
import type { NoteProposal, NotesView, ProjectNote } from "../../types/api";
import styles from "./NotesPanel.module.css";

const ACTION = { add: "新增", change: "修改", delete: "刪除" } as const;

export function NotesPanel() {
  const env = useFactoryEnv();
  const state = useFactoryState();
  const project = env.projectId ?? state.projectId;
  const [view, setView] = useState<NotesView | null>(null);
  /** Shown where the button was pressed: by a note, or "add". */
  const [error, setError] = useState<{ text: string; at: number | "add" | null } | null>(null);
  const [busy, setBusy] = useState(false);
  const [text, setText] = useState("");
  const statusRef = useRef<HTMLParagraphElement>(null);
  const waiting = Object.keys(state.awaiting).length; // a session that ends may have proposed something

  const load = useCallback(async () => {
    if (!project) return;
    try {
      setView(await env.api.notes(project));
      setError(null);
    } catch (err) {
      setError({ text: err instanceof ApiRequestError ? err.detail : "載入失敗，請再試一次。", at: null });
    }
  }, [env.api, project]);
  useEffect(() => { void load(); }, [load, waiting]);

  /** True when it worked. The list is read again either way: someone else may have changed it. */
  async function run(at: number | "add", work: () => Promise<unknown>): Promise<boolean> {
    setBusy(true);
    setError(null);
    let failed: string | null = null;
    try {
      await work();
    } catch (err) {
      failed = err instanceof ApiRequestError ? err.detail : "儲存失敗，請再試一次。";
    }
    await load();
    if (failed) setError({ text: failed, at });
    setBusy(false);
    if (!failed) statusRef.current?.focus();
    return failed === null;
  }

  if (!project || env.mode === "replay") return <p className={ui.hint}>回放模式沒有後端，不能看專案筆記。</p>;
  if (!view) return error ? <p className={ui.err} role="alert">{error.text}</p> : <p className={ui.hint}>載入中…</p>;
  const { notes, proposals, limits } = view;
  const here = (at: number | "add" | null) => at === "add" || [...notes, ...proposals].some((n) => n.id === at);
  const errorAt = (at: number | "add") => (error?.at === at ? error.text : null);

  async function add(e: FormEvent) {
    e.preventDefault();
    if (await run("add", () => env.api.addNote(project!, text))) setText("");
  }
  return (
    <div className={styles.notes} aria-busy={busy || undefined}>
      <p className={ui.hint}>每個 Claude Code session 開始時都會讀到這些筆記。固定座位的線不使用。</p>
      <p ref={statusRef} tabIndex={-1} role="status" className={styles.count}>
        {notes.length} 條筆記（最多 {limits.notes} 條）{proposals.length > 0 && `，${proposals.length} 個提議等你決定`}
      </p>
      {error && !here(error.at) && <p className={ui.err} role="alert">{error.text}</p>}
      {view.proposals_full && <p className={ui.err}>待處理的提議已滿，新的提議不會再收進來。請先處理下面的提議。</p>}

      {proposals.length > 0 && (
        <section aria-label="等你決定的提議">
          <h3>等你決定的提議</h3>
          <ul className={styles.list}>
            {proposals.map((n) => (
              <NoteRow key={n.id} note={n} proposal={n} max={limits.text} busy={busy} error={errorAt(n.id)}
                onAccept={() => run(n.id, () => env.api.changeNote(project, n.id, { accept: true }))}
                onSave={(t) => run(n.id, () => env.api.changeNote(project, n.id, { text: t }))}
                onRemove={() => run(n.id, () => env.api.deleteNote(project, n.id))} />
            ))}
          </ul>
        </section>
      )}
      <section aria-label="目前的筆記">
        <h3>目前的筆記</h3>
        {notes.length === 0 ? <p className={ui.hint}>還沒有筆記。</p> : (
          <ul className={styles.list}>
            {notes.map((n) => (
              <NoteRow key={n.id} note={n} max={limits.text} busy={busy} error={errorAt(n.id)}
                onSave={(t) => run(n.id, () => env.api.changeNote(project, n.id, { text: t }))}
                onRemove={() => run(n.id, () => env.api.deleteNote(project, n.id))} />
            ))}
          </ul>
        )}
      </section>
      <form className={styles.add} onSubmit={(e) => void add(e)}>
        <label className={ui.field}>
          <span>新增一條（最多 {limits.text} 字）</span>
          <textarea className={ui.input} value={text} maxLength={limits.text} onChange={(e) => setText(e.target.value)} />
        </label>
        <button type="submit" className={`${ui.btn} ${ui.primary}`} disabled={busy || text.trim() === ""}>新增筆記</button>
        {errorAt("add") && <p className={ui.err} role="alert">{errorAt("add")}</p>}
      </form>
    </div>
  );
}

interface NoteRowProps {
  note: ProjectNote;
  proposal?: NoteProposal;
  max: number;
  busy: boolean;
  error: string | null;
  onAccept?: () => Promise<boolean>;
  onSave: (text: string) => Promise<boolean>;
  onRemove: () => Promise<boolean>;
}

function NoteRow({ note, proposal, max, busy, error, onAccept, onSave, onRemove }: NoteRowProps) {
  const [draft, setDraft] = useState<string | null>(null);
  const id = useId();
  const refused = error && <p className={ui.err} role="alert">{error}</p>;
  const from = note.task_id ? `來自任務 ${taskLabel(note.task_id)}` : "你新增的";
  if (draft !== null) {
    return (
      <li className={styles.row}>
        <form onSubmit={(e) => { e.preventDefault(); void onSave(draft).then((ok) => ok && setDraft(null)); }}
          onKeyDown={(e) => { if (e.key === "Escape") { e.stopPropagation(); setDraft(null); } }}>
          <label className={ui.field}>
            <span>修改內容</span>
            <textarea autoFocus className={ui.input} value={draft} maxLength={max} onChange={(e) => setDraft(e.target.value)} />
          </label>
          <div className={`${ui.actions} ${styles.rowActions}`}>
            <button type="submit" className={`${ui.btn} ${ui.small} ${ui.primary}`} disabled={busy || draft.trim() === ""}>儲存</button>
            <button type="button" className={`${ui.btn} ${ui.small}`} onClick={() => setDraft(null)}>取消</button>
          </div>
          {refused}
        </form>
      </li>
    );
  }
  return (
    <li className={styles.row} data-note={note.id}>
      <p id={id} className={styles.text}>{proposal && <ProposalText n={proposal} />}{!proposal && note.text}</p>
      <p className={ui.hint}>{from}</p>
      <div className={`${ui.actions} ${styles.rowActions}`}>
        {onAccept && <button type="button" className={`${ui.btn} ${ui.small} ${ui.primary}`} aria-describedby={id} disabled={busy || proposal?.stale} onClick={() => void onAccept()}>存入</button>}
        {proposal?.action !== "delete" && <button type="button" className={`${ui.btn} ${ui.small}`} aria-describedby={id} disabled={busy} onClick={() => setDraft(note.text)}>修改</button>}
        <button type="button" className={`${ui.btn} ${ui.small} ${ui.danger}`} aria-describedby={id} disabled={busy} onClick={() => void onRemove()}>{proposal ? "拒絕" : "刪除"}</button>
      </div>
      {refused}
    </li>
  );
}

/** What a proposal would do, in words; also in the list to tick when changes are approved. */
export function ProposalText({ n }: { n: NoteProposal }) {
  return (
    <>
      <span className={styles.action} data-action={n.action}>{ACTION[n.action]}</span>
      {n.action === "change" ? <><del>{n.target_text}</del> → {n.text}</> : n.text}
      {n.stale && <strong className={styles.stale}>　原條目已變更，不能直接存入</strong>}
    </>
  );
}
