import { act, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { vi } from "vitest";
import { ApiRequestError } from "../../net/api";
import { ready } from "../../test/factories";
import { renderWith, stubApi } from "../../test/render";
import { NoteWall } from "./NoteWall";
import { PanelsProvider } from "./PanelsContext";
import { TaskDetail } from "./TaskDetail";

const state = { ...ready(), taskStore: "db" as const };
const counts = { pending: 1, in_progress: 0, awaiting_approval: 0, done: 0, failed: 0 };
const note = { task_id: "t1", title: "加登入頁", priority: "medium", status: "pending", pipeline_id: "main", outcome: null, reason: null, rework_count: 0,
  path: [], cost_usd: null, started_at: null, finished_at: null, deliverable_count: 0, runs: 0, stale: false, seats: [] };

it("reloads the list the wall shows now, not the one it showed when the cancel was confirmed", async () => {
  let answer = (_: unknown) => {};
  const history = vi.fn().mockResolvedValue({ items: [note], total: 1, counts });
  const api = stubApi({ history, cancelTask: vi.fn().mockReturnValue(new Promise((r) => { answer = r; })) });
  renderWith(<PanelsProvider><NoteWall initial="inbox" /></PanelsProvider>, state, { api, projectId: "demo" });
  await userEvent.click(await screen.findByRole("button", { name: "取消任務：加登入頁" }));
  await userEvent.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: "取消任務" }));
  await userEvent.click(screen.getByRole("button", { name: /^完成/ }));
  const before = history.mock.calls.length;
  await act(async () => answer({ task: null }));
  expect(history.mock.calls.length).toBe(before + 1);
  expect(history.mock.calls.at(-1)![1].status).toEqual(["pending", "done"]);
});

it("the detail of a task cancelled elsewhere says so, without 重試", async () => {
  const task = { id: "t1", title: "加登入頁", description: "", priority: "medium", status: "pending", approval: "none", rework_count: 0, created_at: "2026-11-17T09:00:00" };
  const detail = { task, status_history: [], logs: [], deliverables: [], runs: [], agent_outputs: [], startable: false,
    usage: { input_tokens: 0, output_tokens: 0, cost: 0, call_count: 0 } };
  const taskDetail = vi.fn().mockResolvedValueOnce(detail).mockRejectedValue(new ApiRequestError(404, "Unknown task: t1"));
  const r = renderWith(<TaskDetail taskId="t1" />, state, { api: stubApi({ taskDetail }), projectId: "demo" });
  await screen.findByRole("button", { name: "取消任務：加登入頁" });
  r.update({ ...state, cancelled: 1 });
  expect(await screen.findByText(/這張任務已經不在了/)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /重試|取消任務/ })).toBeNull();
});
