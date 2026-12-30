// REST contract. Source of truth: specs/live-action-hud/plan.md §7 (FROZEN 2026-11-17) and the
// existing endpoints in backend/api/{projects,tasks}.py.
// Response shapes follow §7.1a (added 2026-11-17 as part of the same freeze).
// Times are ISO 8601 strings, money is a number (USD), missing values are null (keys are never omitted).

import type {
  AgentKind,
  RunCommandSummary,
  RunnerStatus,
  AgentView,
  Approval,
  HistoryCounts,
  LlmChoice,
  LlmModelOption,
  Look,
  PipelineRoute,
  PipelineView,
  Priority,
  TaskRecord,
  TaskStatus,
  UsageSummary,
  SessionSettings,
} from "./events";

/** FastAPI error body: `detail` is a string (our HTTPException) or Pydantic's 422 list. */
export interface ApiErrorBody {
  detail?: string | Array<{ loc?: Array<string | number>; msg?: string }>;
  errors?: unknown[];
}

/** Normalised error thrown by `net/api.ts` (F4). */
export interface ApiError {
  status: number;
  detail: string;
  errors: unknown[];
}

// ---- projects --------------------------------------------------------------

export interface AgentConfigInfo {
  name: string;
  role: string;
  description: string;
  llm_provider: string;
  llm_model: string;
}

export interface ProjectInfo {
  id: string;
  name: string;
  path: string;
  agents: unknown[];
  task_count: number;
  active_task_count: number;
  status: string;
}

export interface ProjectsResponse {
  projects: ProjectInfo[];
  mock_mode: boolean;
  providers: string[];
}

/** Importing code as a new project (plan §8). */
export type ImportSource = { type: "local"; path: string } | { type: "github"; url: string; ref?: string };
export interface LocalDirsResponse {
  enabled: boolean;
  dirs: string[];
}
export interface ImportStats {
  files: number;
  bytes: number;
  skipped: Record<string, number>;
  sha?: string;
}
export interface ImportStatusResponse {
  status: "queued" | "copying" | "done" | "failed";
  project_id: string;
  stats: ImportStats | null;
  error?: string;
}

/** A staffing proposal (plan §8). A built-in seat has only `id`, `reason` and maybe `llm`. */
export interface ProposedSeat {
  id: string;
  reason: string;
  display_name?: string;
  duty?: string;
  kind?: "make" | "check";
  look?: Look;
  prompt?: string;
  llm?: LlmChoice;
}
export interface StaffingProposal {
  summary: string;
  seats: ProposedSeat[];
}
export interface FieldError {
  field: string;
  message: string;
}
export interface StaffingView {
  proposal_id: string;
  status: "running" | "awaiting_review" | "applied" | "rejected" | "failed";
  phase: string | null;
  proposal: StaffingProposal | null;
  errors: FieldError[];
  fallback: boolean;
}
/** `decision_used` is false when an earlier decision had already taken effect. */
export type StaffingResult = StaffingView & { effective: Effective | null; decision_used: boolean };
export type StaffingDecision = { action: "reject" } | { action: "accept"; proposal?: StaffingProposal };

/** `GET /api/health`; `force_mock` is added by backend Task 3b. */
export interface HealthResponse {
  status: string;
  mock_mode: boolean;
  providers: string[];
  force_mock: boolean;
  /** Absent on a server from before the session lines. */
  sessions?: SessionStatus;
}

/** Whether a line can run as Claude Code sessions here; `reason` is for the user. */
export interface SessionStatus {
  mode: "off" | "fake" | "remote";
  ok: boolean;
  reason: string | null;
}

// ---- tasks -----------------------------------------------------------------

export interface TasksResponse {
  tasks: TaskRecord[];
}

export interface NewTaskRequest {
  title: string;
  description?: string;
  priority?: Priority;
  approval?: Approval;
  /** The line to run on; omitted = chosen by the lines' rules, else the default line. */
  pipeline?: string;
}

export interface NewTaskResponse {
  task: TaskRecord;
}

export interface ApproveResponse {
  task_id: string;
  decision: "approved";
}

export interface RejectRequest {
  note: string;
}

export interface RejectResponse {
  task_id: string;
  decision: "rejected";
  note: string;
}

/** One file a session changed. `lines`: a unified diff without its header; null for a file that is not text. */
export interface ChangedFile {
  path: string;
  kind: "added" | "modified" | "deleted";
  old_size: number;
  new_size: number;
  added: number;
  removed: number;
  lines?: string[] | null;
  cut?: boolean;
}

/** The lead ("lead") or a subagent of a session: its part, how it ended and what it cost. */
export interface SessionPerson {
  id: string;
  name: string;
  role: string;
  model: string | null;
  status: string;
  summary: string;
  input_tokens: number;
  output_tokens: number;
  cost_usd: number;
  /** What it ran in the shell, oldest first; the last 200. */
  commands: { turn: number; command: string }[];
}

export interface ProjectNote {
  id: number;
  text: string;
  /** Null for one the user wrote. */
  task_id: string | null;
  created_at: string;
  updated_at: string;
}

export interface NoteProposal extends ProjectNote {
  action: "add" | "change" | "delete";
  target_id: number | null;
  target_text: string | null;
  /** The note it is about reads differently now. */
  stale: boolean;
}

export interface NotesView {
  notes: ProjectNote[];
  proposals: NoteProposal[];
  proposals_full: boolean;
  limits: { notes: number; text: number; bytes: number; proposals: number };
}

/** A proposal to take over with the approval, with the user's wording if it was changed. */
export interface NotePick {
  id: number;
  text?: string;
}

/** `GET /tasks/{id}/changes`: what the newest session of a task did. */
export interface TaskChanges {
  session_id: string;
  status: string;
  error: string | null;
  state: "proposed" | "applied" | "undone" | null;
  /** To send along with the approval: the changes the user has seen. */
  revision: string | null;
  /** False: only the list of files is left, without their diffs. */
  kept: boolean;
  files: ChangedFile[];
  /** Files that are never written, with the reason. */
  skipped: Record<string, string>;
  /** Old files that could not go back to their place when a write was undone. */
  beside: string[];
  agents: SessionPerson[];
  tests_passed: boolean | null;
  cost_usd: number;
  budget_usd: number;
}

export interface StatusHistoryEntry {
  /** The agent name in the log file (e.g. `PM_agent`, or a custom agent's id). */
  agent: string;
  status: string;
  timestamp: string;
  /** Task 26a: roster name (or the run's seat-snapshot name for a deleted agent), else the id. Absent in older data. */
  display_name?: string;
}

export interface LogEntry {
  name: string;
  agent: string;
  timestamp: string;
  status: string;
  execution_time: number;
  size: number;
  content: string;
  content_url: string;
  /** Task 26a: roster name (or the run's seat-snapshot name for a deleted agent), else the id. Absent in older data. */
  display_name?: string;
}

export interface DeliverableEntry {
  name: string;
  size: number;
  download_url: string;
}

export interface TaskRunStep {
  seq: number;
  kind: "station" | "rework" | "gate";
  station: string;
  status: string;
  note: string | null;
  at: string;
}

/** `GET /tasks/{tid}` → `runs[]`, newest `run_no` first; `[]` in file mode (§7.1a). */
export interface TaskRun {
  run_no: number;
  pipeline_id: string | null;
  outcome: "done" | "failed" | null;
  reason: string | null;
  rework_count: number;
  started_at: string;
  finished_at: string | null;
  cost_usd: number;
  input_tokens: number;
  output_tokens: number;
  imported: boolean;
  seats: SeatSnapshot[];
  steps: TaskRunStep[];
  /** One entry per pass of an execution seat, oldest first; absent in older data (execution station). */
  executions?: RunExecution[];
}

/** `GET /tasks/{tid}` → `runs[].executions[]`: the commands of one pass, never their output. */
export interface RunExecution {
  station: string;
  /** 1, 2, … within the run (a rework runs the station again). */
  seq: number;
  passed: boolean;
  commands: RunCommandSummary[];
  /** Name of the report deliverable, or null when none was written. */
  report_path: string | null;
  report_url?: string | null;
  at: string;
}

/** One entry per station, ordered by the newest run's seats; `content` is capped at 20,000 chars. */
export interface AgentOutput {
  station: string;
  display_name: string;
  content: string;
  truncated: boolean;
}

export interface TaskDetailResponse {
  task: TaskRecord;
  status_history: StatusHistoryEntry[];
  logs: LogEntry[];
  deliverables: DeliverableEntry[];
  usage: UsageSummary;
  runs: TaskRun[];
  agent_outputs: AgentOutput[];
  /** True while the server (AUTO_START_TASKS=off) keeps this pending task waiting for `POST .../start`. Absent in older data. */
  startable?: boolean;
}

// ---- execution station -----------------------------------------------------

/** One command of a project's execution settings (`ExecutionCommand`). */
export interface ExecutionCommandSetting {
  argv: string[];
  required: boolean;
  timeout_s: number;
  fail_on_output: boolean;
}

/** `projects.settings.execution` (`ExecutionSettings.model_dump()`). */
export interface ExecutionSettingsView {
  enabled: boolean;
  template: string | null;
  image: string;
  env: Record<string, string>;
  commands: ExecutionCommandSetting[];
  total_timeout_s: number;
  exclude: string[];
  suggest_allow: string[];
  max_suggested: number;
}

/** `GET /projects/{p}/execution`; also the body of a successful `PUT`. */
export interface ExecutionOverview {
  settings: ExecutionSettingsView;
  runner: RunnerStatus;
  /** Images a project may choose (the runner's allowlist as the backend sees it). */
  images: string[];
  /** Ids of the run seats in the project's roster. */
  run_seats: string[];
  /** Each run agent and whether it follows these settings or has its own (plan 10.2a E-c4); absent from older servers. */
  run_agents?: RunAgentSummary[];
}

/** `GET /execution` → `run_agents[]`. */
export interface RunAgentSummary {
  id: string;
  display_name: string;
  follows_default: boolean;
}

/** A run agent's settings: the project's minus the master switch, which stays with the project. */
export type AgentExecutionSettings = Omit<ExecutionSettingsView, "enabled">;

/** `GET /projects/{p}/agents/{id}/execution`; also the body of a successful `PUT`. */
export interface AgentExecutionView {
  agent_id: string;
  /** No settings of its own: it runs with the project's. */
  follows_default: boolean;
  /** Its own settings, or null when it follows the project's. */
  settings: AgentExecutionSettings | null;
  /** What it really runs with (`enabled` is the project's switch). */
  effective_settings: ExecutionSettingsView;
}

/** `PUT /projects/{p}/agents/{id}/execution` → 200 (`now`) or 202 (`next_task`). */
export interface AgentExecutionPutResponse extends AgentExecutionView {
  effective: Effective;
}

/** `PUT /projects/{p}/execution` → 200 (`now`) or 202 (`next_task`): the new overview. */
export interface ExecutionPutResponse extends ExecutionOverview {
  effective: Effective;
}

/** `GET /execution/templates` item: a template's settings under its name. */
export interface ExecutionTemplate extends ExecutionSettingsView {
  name: string;
}

// ---- agents, pipelines, settings -------------------------------------------

export interface AgentsResponse {
  agents: AgentView[];
  pipelines: PipelineView[];
}

export interface NewAgentRequest {
  display_name: string;
  duty: string;
  /** Omitted for `kind: "run"` (no model is called, so there is nothing to instruct). */
  prompt?: string;
  kind: AgentKind;
  look: Look;
  llm?: LlmChoice | null;
  id?: string;
  after?: string | null;
  pipeline_id?: string;
}

export type Effective = "now" | "next_task";

export interface NewAgentResponse {
  agent: AgentView;
  effective: Effective;
}

export interface AgentDetailResponse extends AgentView {
  prompt: string;
  llm_provider: string;
  llm_model: string;
}

export interface UpdateAgentRequest {
  display_name?: string;
  duty?: string;
  prompt?: string;
  kind?: AgentKind;
  look?: Look;
  llm?: LlmChoice | null;
}

/** `PUT /agents/{id}`; 200 = now, 202 = next_task. */
export interface UpdateAgentResponse {
  agent: AgentView;
  effective: Effective;
}

export interface DeleteAgentResponse {
  agent_id: string;
  effective: Effective;
}

export interface ImportAgentsResponse {
  agents: AgentView[];
  pipelines: PipelineView[];
  effective: Effective;
}

export interface PipelinesResponse {
  pipelines: PipelineView[];
}

/** `PUT /pipelines/{id}`: at least one of the three. */
export interface PutPipelineRequest {
  seats?: string[];
  name?: string;
  route?: PipelineRoute | null;
  /** Only while the line is idle (409 else); `seats` go with "seats", `session` with "session". */
  mode?: "seats" | "session";
  session?: SessionSettings;
}

/** `POST /pipelines`: a new line (never the default); without `id` the server makes one. */
export interface NewPipelineRequest {
  id?: string;
  name: string;
  /** Not for a session line: it has only its lead. */
  seats?: string[];
  route?: PipelineRoute | null;
  mode?: "seats" | "session";
  session?: SessionSettings;
}

/** 201: the new line runs at once. */
export interface NewPipelineResponse {
  pipeline: PipelineView;
  effective: "now";
}

/** 200; its queued tasks go to the default line. */
export interface DeletePipelineResponse {
  pipeline_id: string;
  effective: "now";
}

export interface PutPipelineResponse {
  pipeline: PipelineView;
  effective: Effective;
}

/** `GET /settings`: the same information as the snapshot's `llm` (`llm` is `llm.project`). */
export interface SettingsResponse {
  llm: LlmChoice;
  force_mock: boolean;
  anthropic_key_present: boolean;
  models: LlmModelOption[];
}

export interface PutSettingsRequest {
  llm: LlmChoice;
}

export interface PutSettingsResponse extends SettingsResponse {
  effective: Effective;
}

/** `POST /tasks/{tid}/start` → 202; 409 when the task is not waiting to be started. */
export interface StartResponse {
  task: TaskRecord;
}

/** `POST /tasks/{tid}/rerun` → 202; 409 when the task is not done/failed. */
export interface RerunResponse {
  task: TaskRecord;
}

// ---- history ---------------------------------------------------------------

export interface SeatSnapshot {
  id: string;
  display_name: string;
  look: Look;
  kind: AgentKind;
}

export interface HistoryItem {
  task_id: string;
  title: string;
  priority: Priority;
  status: TaskStatus;
  pipeline_id: string | null;
  outcome: "done" | "failed" | null;
  reason: string | null;
  rework_count: number;
  /** Station ids the note passed through; every id is present in `seats`. */
  path: string[];
  cost_usd: number | null;
  started_at: string | null;
  finished_at: string | null;
  deliverable_count: number;
  runs: number;
  stale: boolean;
  /** Whether the last execution pass of the newest run passed; null/absent when it had none. */
  run_passed?: boolean | null;
  /** Newest run's seat snapshot (current lineup when no run yet; built-in three in file mode). */
  seats: SeatSnapshot[];
}

export interface HistoryResponse {
  items: HistoryItem[];
  total: number;
  counts: HistoryCounts;
}

export interface HistoryQuery {
  status?: TaskStatus[];
  pipeline?: string;
  limit?: number;
  offset?: number;
}
