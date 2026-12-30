// Whether a line can run as Claude Code sessions here, and if not, why (`GET /api/health`, plan S1).

import { useEffect, useState } from "react";
import { LEAD_ID } from "../lib/sessionLine";
import { useFactoryEnv, useFactoryState } from "../state/FactoryProvider";
import type { SessionStatus } from "../types/api";

const UNKNOWN: SessionStatus = { mode: "off", ok: false, reason: "無法向伺服器確認" };

/** `reason` null: it can. `loading`: the server has not answered yet. */
export function useSessionStatus(): { loading: boolean; reason: string | null } {
  const env = useFactoryEnv();
  const state = useFactoryState();
  const live = env.mode === "live";
  const [status, setStatus] = useState<SessionStatus | null>(null);

  useEffect(() => {
    if (!live) return;
    let cancelled = false;
    env.api
      .health()
      .then((h) => !cancelled && setStatus(h.sessions ?? UNKNOWN))
      .catch(() => !cancelled && setStatus(UNKNOWN));
    return () => {
      cancelled = true;
    };
  }, [env.api, live]);

  if (!live) return { loading: false, reason: "回放模式不能新增 session 線" };
  if (state.agents[LEAD_ID]) return { loading: false, reason: `專案裡已經有 id 是「${LEAD_ID}」的同事，請先刪除或換一個 id` };
  if (status === null) return { loading: true, reason: "正在確認…" };
  return { loading: false, reason: status.ok ? null : (status.reason ?? UNKNOWN.reason) };
}
