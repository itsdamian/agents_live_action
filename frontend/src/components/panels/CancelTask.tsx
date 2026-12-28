// 「取消」 on a task that has not started (plan §17 O2). It asks first; a task that ran before only
// loses the rerun and goes back to its last result.

import { useLayoutEffect, useRef, useState } from "react";
import { ApiRequestError } from "../../net/api";
import { useFactoryEnv, useFactoryState } from "../../state/FactoryProvider";
import ui from "../../styles/ui.module.css";
import { ConfirmDialog } from "./ConfirmDialog";
import { useToasts } from "./Toasts";

export interface CancelTaskProps {
  taskId: string;
  title: string;
  /** It has finished before and only waits to run again. */
  ranBefore: boolean;
  className?: string;
  /** `gone`: the task no longer exists. */
  onCancelled?: (gone: boolean) => void;
}

/** Nothing in replay and file mode: there is no server, or no database to cancel in. */
export function CancelTask({ taskId, title, ranBefore, className, onCancelled }: CancelTaskProps) {
  const env = useFactoryEnv();
  const state = useFactoryState();
  const toasts = useToasts();
  const [asking, setAsking] = useState(false);
  const busy = useRef(false);
  const button = useRef<HTMLButtonElement>(null);
  const project = env.projectId ?? state.projectId;

  // The button goes with its card (cancelled, or started in the meantime): focus on it, or on its
  // question, then moves to the panel instead of falling out of it. Focus elsewhere is left alone.
  useLayoutEffect(() => {
    const el = button.current;
    const sheet = el?.closest<HTMLElement>("[data-sheet]");
    return () => {
      const at = document.activeElement;
      if (at !== null && (at === el || el?.nextElementSibling?.contains(at))) sheet?.focus({ preventScroll: true });
    };
  }, []);

  if (env.mode === "replay" || state.taskStore !== "db" || !project) return null;

  async function cancel() {
    setAsking(false);
    if (busy.current) return;
    busy.current = true;
    try {
      const { task } = await env.api.cancelTask(project!, taskId);
      toasts.push({ kind: "success", text: task ? `已取消重跑「${title}」。` : `已取消「${title}」。` });
      onCancelled?.(task === null);
    } catch (err) {
      toasts.push({ kind: "error", text: err instanceof ApiRequestError ? err.detail : "取消失敗，請再試一次。" });
    } finally {
      busy.current = false;
    }
  }

  const label = ranBefore ? "取消重跑" : "取消任務";
  return (
    <>
      <button ref={button} type="button" className={className ?? ui.btn} aria-label={`${label}：${title}`} onClick={() => setAsking(true)}>
        {label}
      </button>
      {asking && (
        <ConfirmDialog title={`${label}「${title}」？`} confirmLabel={label} cancelLabel="先不要" onCancel={() => setAsking(false)} onConfirm={() => void cancel()}>
          <p>{ranBefore ? "這張會回到上一次的結果，之前的執行紀錄都會留著。" : "這張還沒開始，取消後會從待辦匣移除，無法復原。"}</p>
        </ConfirmDialog>
      )}
    </>
  );
}
