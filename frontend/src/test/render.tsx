// Test-only: render a component tree with a fixed factory state, toasts and a stubbed API.
import { render } from "@testing-library/react";
import type { ReactElement } from "react";
import { vi } from "vitest";
import { ToastProvider } from "../components/panels/Toasts";
import type { Api } from "../net/api";
import { StaticFactoryProvider, type FactoryEnv } from "../state/FactoryProvider";
import type { FactoryState } from "../state/reducer";
import type { ServerEvent } from "../types/events";
import type { ReplayHandle } from "../net/replay";

/** An API whose methods are all vi.fn(); override the ones a test cares about. */
export function stubApi(over: Record<string, unknown> = {}): Api & Record<string, ReturnType<typeof vi.fn>> {
  const names = ["health", "projects", "tasks", "createTask", "taskDetail", "approve", "reject", "rerun", "agents", "createAgent",
    "agent", "updateAgent", "deleteAgent", "importAgents", "pipelines", "putPipeline", "createPipeline", "deletePipeline", "settings", "putSettings", "history", "putExecution", "start", "cancelTask", "agentExecution", "putAgentExecution",
    "localDirs", "startImport", "importStatus"];
  const api: Record<string, unknown> = {
    exportAgentsUrl: (p: string) => `/api/projects/${p}/agents/export`,
    tasksExportUrl: (p: string) => `/api/projects/${p}/tasks/export`,
  };
  for (const n of names) api[n] = vi.fn().mockResolvedValue({});
  // Execution station off unless a test says otherwise.
  api.replayHistory = vi.fn().mockResolvedValue({ items: [], total: 0, counts: { pending: 0, in_progress: 0, awaiting_approval: 0, done: 0, failed: 0 } });
  api.executionTemplates = vi.fn().mockResolvedValue({ templates: [] });
  api.execution = vi.fn().mockResolvedValue(executionOverview());
  return Object.assign(api, over) as never;
}

/** `GET /execution` answer; the default is "switched off, runner off". */
export function executionOverview(over: {
  enabled?: boolean; mode?: "off" | "fake" | "remote"; ok?: boolean;
  runAgents?: { id: string; display_name: string; follows_default: boolean }[];
} = {}) {
  const mode = over.mode ?? "off";
  const runAgents = over.runAgents ?? [];
  return {
    settings: { enabled: over.enabled ?? false, template: "go", image: "", env: {}, commands: [], total_timeout_s: 300, exclude: [], suggest_allow: [], max_suggested: 3 },
    runner: { mode, ok: over.ok ?? mode !== "off" },
    images: ["golang:1.27-bookworm@sha256:abc", "ala-sandbox-java:21-1"],
    run_seats: runAgents.map((a) => a.id),
    run_agents: runAgents,
  };
}

export function fakeReplay() {
  const emitted: ServerEvent[] = [];
  const handle: ReplayHandle = { stop: () => {}, emit: (e) => emitted.push(e), finished: false };
  return { emitted, handle };
}

export function renderWith(ui: ReactElement, state: FactoryState, env: Partial<FactoryEnv> = {}) {
  const wrap = (s: FactoryState, el: ReactElement) => (
    <StaticFactoryProvider state={s} env={env}>
      <ToastProvider>{el}</ToastProvider>
    </StaticFactoryProvider>
  );
  const r = render(wrap(state, ui));
  return { ...r, update: (s: FactoryState, el: ReactElement = ui) => r.rerender(wrap(s, el)) };
}
