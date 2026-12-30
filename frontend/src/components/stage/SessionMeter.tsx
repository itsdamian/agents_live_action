// Above the desks of a session line while it has a task: what it cost so far, and 中止 (plan S11, S12).

import { useState } from "react";
import { ApiRequestError } from "../../net/api";
import { formatCost } from "../../lib/format";
import { taskLabel } from "../../lib/notePath";
import { useFactoryEnv, useFactoryState } from "../../state/FactoryProvider";
import type { RunningSession } from "../../types/events";
import { ConfirmDialog } from "../panels/ConfirmDialog";
import { useOptionalToasts } from "../panels/Toasts";
import ui from "../../styles/ui.module.css";
import styles from "./SessionMeter.module.css";

export interface SessionMeterProps {
  running: RunningSession;
  /** It waits for the user: nothing is at work that could be stopped. */
  waiting: boolean;
}

export function SessionMeter({ running, waiting }: SessionMeterProps) {
  const env = useFactoryEnv();
  const state = useFactoryState();
  const toasts = useOptionalToasts();
  const [asking, setAsking] = useState(false);
  const [busy, setBusy] = useState(false);
  const { cost_usd: cost, budget_usd: budget, task_id: taskId } = running;
  const share = budget > 0 ? Math.min(1, cost / budget) : 0;
  const project = env.projectId ?? state.projectId;

  async function stop() {
    setAsking(false);
    if (!project) return;
    setBusy(true);
    try {
      await env.api.stopTask(project, taskId);
    } catch (err) {
      toasts?.push({ kind: "error", text: err instanceof ApiRequestError ? err.detail : "中止失敗，請再試一次。" });
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className={styles.meter} data-session-meter={taskId}>
      <span className={styles.cost}>
        <span className={styles.bar} data-high={share >= 0.8 || undefined} aria-hidden="true"><i style={{ width: `${share * 100}%` }} /></span>
        <span>{taskLabel(taskId)}　花費 {formatCost(cost)}／上限 {formatCost(budget)}{state.forceMock && "（Mock，不收費）"}</span>
      </span>
      {!waiting && env.mode === "live" && (
        <button type="button" className={`${ui.btn} ${ui.small} ${ui.danger}`} disabled={busy} onClick={() => setAsking(true)}>中止</button>
      )}
      {asking && (
        <ConfirmDialog title="中止這張任務？" confirmLabel="中止" cancelLabel="繼續做" onCancel={() => setAsking(false)} onConfirm={() => void stop()}>
          <p>session 會馬上停下來，不再花錢；任務標為失敗，專案不會有任何改變。</p>
        </ConfirmDialog>
      )}
    </div>
  );
}
