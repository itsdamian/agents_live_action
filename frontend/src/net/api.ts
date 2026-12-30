// Typed fetch wrapper for the REST API (plan §7, §7.1a). No data-fetching library (D11).
// Every non-2xx response (and every network failure) becomes an `ApiRequestError`
// carrying `{status, detail, errors}`; `detail` is already a readable string.

import type {
  AgentDetailResponse,
  AgentsResponse,
  ApiError,
  ApiErrorBody,
  ApproveResponse,
  DeleteAgentResponse,
  AgentExecutionPutResponse,
  AgentExecutionSettings,
  AgentExecutionView,
  ExecutionOverview,
  ExecutionSettingsView,
  ExecutionPutResponse,
  ExecutionTemplate,
  HealthResponse,
  HistoryQuery,
  HistoryResponse,
  ImportAgentsResponse,
  ImportSource,
  ImportStatusResponse,
  LocalDirsResponse,
  NewAgentRequest,
  NewAgentResponse,
  NewTaskRequest,
  NewTaskResponse,
  NewPipelineRequest,
  NewPipelineResponse,
  DeletePipelineResponse,
  PipelinesResponse,
  ProjectsResponse,
  PutPipelineRequest,
  PutPipelineResponse,
  PutSettingsRequest,
  PutSettingsResponse,
  RejectResponse,
  RerunResponse,
  TaskChanges,
  NotePick,
  NotesView,
  ProjectNote,
  StaffingDecision,
  StaffingResult,
  StaffingView,
  StartResponse,
  SettingsResponse,
  TaskDetailResponse,
  TasksResponse,
  UpdateAgentRequest,
  UpdateAgentResponse,
} from "../types/api";
import type { TaskRecord } from "../types/events";

export type ApiFetch = (input: string, init?: RequestInit) => Promise<Response>;

export class ApiRequestError extends Error implements ApiError {
  readonly status: number;
  readonly detail: string;
  readonly errors: unknown[];
  /** The server's own `detail` when `detail` was replaced by a readable text (503). */
  readonly serverDetail?: string;
  /** 409 of a session line: the files that were changed in the meantime. */
  conflicts: string[] = [];
  constructor(status: number, detail: string, errors: unknown[] = [], serverDetail?: string) {
    super(detail);
    this.name = "ApiRequestError";
    this.status = status;
    this.detail = detail;
    this.errors = errors;
    if (serverDetail !== undefined) this.serverDetail = serverDetail;
  }
}

/** Turn a FastAPI error body into `{detail, errors}` (string detail, or Pydantic's 422 list). */
export function normalizeError(
  body: unknown,
  status: number,
  statusText: string,
): { detail: string; errors: unknown[] } {
  const fallback = `${status} ${statusText}`.trim();
  if (typeof body !== "object" || body === null) return { detail: fallback, errors: [] };
  const { detail, errors } = body as ApiErrorBody;
  const extra = Array.isArray(errors) ? errors : [];
  if (typeof detail === "string" && detail !== "") return { detail, errors: extra };
  if (Array.isArray(detail)) {
    const msg = detail
      .map((e) => {
        const field = Array.isArray(e.loc) ? e.loc[e.loc.length - 1] : undefined;
        return field !== undefined && field !== "body" ? `${field}: ${e.msg ?? ""}` : (e.msg ?? "");
      })
      .filter((m) => m !== "")
      .join("; ");
    return { detail: msg || fallback, errors: extra.length > 0 ? extra : detail };
  }
  return { detail: fallback, errors: extra };
}

/**
 * 503 from a write: the server could not initialise the project (DB mode), so it takes no new
 * work until the backend restarts. The server's own text is kept on `serverDetail`.
 */
export const UNAVAILABLE_TEXT = "這個專案目前無法寫入：伺服器初始化專案失敗。請查看伺服器日誌，重新啟動後端後再試。";

const enc = encodeURIComponent;
const JSON_HEADERS = { Accept: "application/json" };

export function createApi(fetchImpl?: ApiFetch) {
  // Resolved lazily so a fetch installed after module load (tests, polyfills) is honoured.
  const doFetch: ApiFetch = fetchImpl ?? ((input, init) => globalThis.fetch(input, init));

  async function request<T>(method: string, path: string, body?: unknown, raw?: { text: string; type: string }): Promise<T> {
    const headers: Record<string, string> = { ...JSON_HEADERS };
    let payload: string | undefined;
    if (raw) {
      headers["Content-Type"] = raw.type;
      payload = raw.text;
    } else if (body !== undefined) {
      headers["Content-Type"] = "application/json";
      payload = JSON.stringify(body);
    }
    let res: Response;
    try {
      res = await doFetch(path, { method, headers, body: payload });
    } catch {
      throw new ApiRequestError(0, "無法連線到伺服器");
    }
    if (!res.ok) {
      let parsed: unknown = null;
      try {
        parsed = await res.json();
      } catch {
        parsed = null;
      }
      const { detail, errors } = normalizeError(parsed, res.status, res.statusText);
      if (res.status === 503) throw new ApiRequestError(503, UNAVAILABLE_TEXT, errors, detail);
      const refused = new ApiRequestError(res.status, detail, errors);
      const paths = (parsed as { conflicts?: unknown } | null)?.conflicts;
      if (Array.isArray(paths)) refused.conflicts = paths.map(String);
      throw refused;
    }
    if (res.status === 204) return undefined as T;
    const type = res.headers.get("Content-Type") ?? "";
    if (!type.includes("json")) return (await res.text()) as T;
    return (await res.json()) as T;
  }

  const p = (project: string) => `/api/projects/${enc(project)}`;
  const get = <T>(path: string) => request<T>("GET", path);
  const send = <T>(method: string, path: string, body?: unknown) => request<T>(method, path, body ?? {});

  return {
    health: () => get<HealthResponse>("/api/health"),
    projects: () => get<ProjectsResponse>("/api/projects"),
    localDirs: () => get<LocalDirsResponse>("/api/imports/local-dirs"),
    startImport: (req: { project_id: string; source: ImportSource }) => send<{ import_id: string }>("POST", "/api/imports", req),
    importStatus: (id: string) => get<ImportStatusResponse>(`/api/imports/${enc(id)}`),

    /** The project's unfinished staffing proposal, if any. */
    openStaffing: (project: string) => get<{ proposal_id: string | null }>(`${p(project)}/staffing`),
    startStaffing: (project: string) => send<{ proposal_id: string }>("POST", `${p(project)}/staffing`),
    staffing: (project: string, id: string) => get<StaffingView>(`${p(project)}/staffing/${enc(id)}`),
    decideStaffing: (project: string, id: string, decision: StaffingDecision) =>
      send<StaffingResult>("POST", `${p(project)}/staffing/${enc(id)}/decision`, decision),

    tasks: (project: string) => get<TasksResponse>(`${p(project)}/tasks`),
    createTask: (project: string, req: NewTaskRequest) => send<NewTaskResponse>("POST", `${p(project)}/tasks`, req),
    taskDetail: (project: string, taskId: string) => get<TaskDetailResponse>(`${p(project)}/tasks/${enc(taskId)}`),
    /** `revision` (session lines): the changes the user has seen; 409 when there are newer ones. */
    approve: (project: string, taskId: string, seen?: { revision: string | null; notes?: NotePick[] }) =>
      send<ApproveResponse>("POST", `${p(project)}/tasks/${enc(taskId)}/approve`, seen),
    /** `budget_usd` (session lines): what the task may cost from now on, in all. */
    reject: (project: string, taskId: string, note = "", budget_usd?: number) =>
      send<RejectResponse>("POST", `${p(project)}/tasks/${enc(taskId)}/reject`, { note, budget_usd }),
    abandon: (project: string, taskId: string) => send<unknown>("POST", `${p(project)}/tasks/${enc(taskId)}/abandon`),
    /** What a session changed; `path`: that one file in full. */
    changes: (project: string, taskId: string, path?: string) =>
      get<TaskChanges>(`${p(project)}/tasks/${enc(taskId)}/changes${path === undefined ? "" : `?path=${enc(path)}`}`),
    undoChanges: (project: string, taskId: string) =>
      send<{ notes: { id: number; text: string }[] }>("POST", `${p(project)}/tasks/${enc(taskId)}/changes/undo`),
    start: (project: string, taskId: string) => send<StartResponse>("POST", `${p(project)}/tasks/${enc(taskId)}/start`),
    /** `task` is null when it is gone, or the task with its earlier result (only a rerun was called off). */
    cancelTask: (project: string, taskId: string) => request<{ task: TaskRecord | null }>("DELETE", `${p(project)}/tasks/${enc(taskId)}`),
    notes: (project: string) => get<NotesView>(`${p(project)}/notes`),
    addNote: (project: string, text: string) => send<ProjectNote>("POST", `${p(project)}/notes`, { text }),
    /** Change the text of a note or a proposal, or take a proposal over. */
    changeNote: (project: string, id: number, change: { text?: string; accept?: boolean }) =>
      send<NotesView>("PUT", `${p(project)}/notes/${id}`, change),
    /** Delete a note, or turn a proposal down. */
    deleteNote: (project: string, id: number) => request<NotesView>("DELETE", `${p(project)}/notes/${id}`),
    /** End the session that works on the task: it fails as stopped, nothing more is spent. */
    stopTask: (project: string, taskId: string) => send<unknown>("POST", `${p(project)}/tasks/${enc(taskId)}/stop`),
    rerun: (project: string, taskId: string) => send<RerunResponse>("POST", `${p(project)}/tasks/${enc(taskId)}/rerun`),
    /** Absolute-path helpers for links (logs, deliverables come with their own URLs in the detail). */
    tasksExportUrl: (project: string) => `${p(project)}/tasks/export`,

    agents: (project: string) => get<AgentsResponse>(`${p(project)}/agents`),
    createAgent: (project: string, req: NewAgentRequest) => send<NewAgentResponse>("POST", `${p(project)}/agents`, req),
    agent: (project: string, id: string) => get<AgentDetailResponse>(`${p(project)}/agents/${enc(id)}`),
    updateAgent: (project: string, id: string, req: UpdateAgentRequest) =>
      send<UpdateAgentResponse>("PUT", `${p(project)}/agents/${enc(id)}`, req),
    deleteAgent: (project: string, id: string) => request<DeleteAgentResponse>("DELETE", `${p(project)}/agents/${enc(id)}`),
    exportAgentsUrl: (project: string) => `${p(project)}/agents/export`,
    importAgents: (project: string, yaml: string) =>
      request<ImportAgentsResponse>("POST", `${p(project)}/agents/import`, undefined, { text: yaml, type: "application/yaml" }),

    pipelines: (project: string) => get<PipelinesResponse>(`${p(project)}/pipelines`),
    putPipeline: (project: string, pipelineId: string, req: PutPipelineRequest) =>
      send<PutPipelineResponse>("PUT", `${p(project)}/pipelines/${enc(pipelineId)}`, req),
    createPipeline: (project: string, req: NewPipelineRequest) =>
      send<NewPipelineResponse>("POST", `${p(project)}/pipelines`, req),
    deletePipeline: (project: string, pipelineId: string) =>
      request<DeletePipelineResponse>("DELETE", `${p(project)}/pipelines/${enc(pipelineId)}`),

    settings: (project: string) => get<SettingsResponse>(`${p(project)}/settings`),
    putSettings: (project: string, req: PutSettingsRequest) =>
      send<PutSettingsResponse>("PUT", `${p(project)}/settings`, req),

    /** The project's execution settings, the runner status and the allowed images. */
    execution: (project: string) => get<ExecutionOverview>(`${p(project)}/execution`),

    /** Replace the project's execution settings (the whole object). */
    putExecution: (project: string, settings: ExecutionSettingsView) =>
      send<ExecutionPutResponse>("PUT", `${p(project)}/execution`, settings),
    /** A run agent's own execution settings (or null) and what it really runs with. */
    agentExecution: (project: string, agent: string) =>
      get<AgentExecutionView>(`${p(project)}/agents/${enc(agent)}/execution`),
    /** Give a run agent its own settings (the whole object), or null to follow the project's again. */
    putAgentExecution: (project: string, agent: string, settings: AgentExecutionSettings | null) =>
      // `request`, not `send`: `send` turns a missing body into {}, and null here means "follow the default".
      request<AgentExecutionPutResponse>("PUT", `${p(project)}/agents/${enc(agent)}/execution`, settings),
    executionTemplates: () => get<{ templates: ExecutionTemplate[] }>("/api/execution/templates"),

    /** Replay mode: the recorded note-wall data (public/replay/history.json). */
    replayHistory: () => get<HistoryResponse>(`${import.meta.env.BASE_URL}replay/history.json`),

    history: (project: string, q: HistoryQuery = {}) => {
      const params = new URLSearchParams();
      if (q.status && q.status.length > 0) params.set("status", q.status.join(","));
      if (q.pipeline) params.set("pipeline", q.pipeline);
      if (q.limit !== undefined) params.set("limit", String(q.limit));
      if (q.offset !== undefined) params.set("offset", String(q.offset));
      const qs = params.toString();
      return get<HistoryResponse>(`${p(project)}/history${qs ? `?${qs}` : ""}`);
    },
  };
}

export type Api = ReturnType<typeof createApi>;
