// What the add-agent form needs to know about the execution station: is it switched on for this
// project, and can this server run anything at all (runner mode). Live mode asks
// `GET /projects/{p}/execution` once when the form opens; replay has no backend, so the recording's
// runner status decides (a recording without one is treated as a fake runner with the station on).

import { useEffect, useState } from "react";
import { useFactoryEnv, useFactoryState } from "../state/FactoryProvider";
import type { RunnerStatus } from "../types/events";

export interface ExecutionInfo {
  /** The first answer has not arrived yet. */
  loading: boolean;
  /** The project's execution settings are enabled. */
  enabled: boolean;
  runner: RunnerStatus | null;
}

/** Why an execution seat can not be added now, or null when it can (the text the form shows). */
export function executionBlockedReason(info: ExecutionInfo): string | null {
  if (info.loading) return "正在確認執行環境…";
  if (info.runner?.mode === "off") return "這台伺服器沒有啟用 runner（RUNNER_MODE=off）。請用 compose.runner.yml 啟動。";
  if (!info.enabled) return "這個專案還沒啟用執行站。先到「執行環境」設定打開。";
  if (info.runner !== null && !info.runner.ok) return "runner 目前連不上，請稍後再試。";
  return null;
}

export function useExecutionInfo(): ExecutionInfo {
  const env = useFactoryEnv();
  const state = useFactoryState();
  const project = env.projectId ?? state.projectId;
  const live = env.mode === "live";
  const [enabled, setEnabled] = useState<boolean | null>(null);
  const [runner, setRunner] = useState<RunnerStatus | null>(null);

  useEffect(() => {
    if (!live || !project) return;
    let cancelled = false;
    env.api
      .execution(project)
      .then((o) => {
        if (cancelled) return;
        setEnabled(o.settings.enabled);
        setRunner(o.runner);
      })
      .catch(() => {
        if (!cancelled) setEnabled(false);
      });
    return () => {
      cancelled = true;
    };
  }, [env.api, live, project]);

  if (!live) return { loading: false, enabled: true, runner: state.runner ?? { mode: "fake", ok: true } };
  // The snapshot keeps the runner status current; the overview only decides `enabled`.
  return { loading: enabled === null, enabled: enabled ?? false, runner: state.runner ?? runner };
}
