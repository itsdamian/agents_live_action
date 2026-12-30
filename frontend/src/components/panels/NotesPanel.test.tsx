// "專案筆記" (specs/claude-session-lines, Task 25).

import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ApiRequestError } from "../../net/api";
import { ready } from "../../test/factories";
import { renderWith, stubApi } from "../../test/render";
import type { NoteProposal, NotesView, ProjectNote } from "../../types/api";
import { NotesPanel } from "./NotesPanel";

const note = (id: number, over: Partial<ProjectNote> = {}): ProjectNote => ({ id, text: `筆記 ${id}`, task_id: null, created_at: "", updated_at: "", ...over });
const proposal = (id: number, over: Partial<NoteProposal> = {}): NoteProposal =>
  ({ ...note(id, { task_id: "task-003" }), action: "add", target_id: null, target_text: null, stale: false, ...over });
const view = (over: Partial<NotesView> = {}): NotesView =>
  ({ notes: [], proposals: [], proposals_full: false, limits: { notes: 40, text: 300, bytes: 8192, proposals: 40 }, ...over });
const open = (v: NotesView, more = {}) => {
  const api = stubApi({ notes: vi.fn().mockResolvedValue(v), addNote: vi.fn().mockResolvedValue({}), changeNote: vi.fn().mockResolvedValue({}), deleteNote: vi.fn().mockResolvedValue({}), ...more });
  renderWith(<NotesPanel />, ready(), { api, projectId: "demo", mode: "live" });
  return api;
};
const row = async (id: number) => within(await vi.waitFor(() => document.querySelector(`[data-note="${id}"]`) as HTMLElement ?? Promise.reject(new Error("no row"))));

it("takes a proposal over, or turns it down", async () => {
  const api = open(view({ proposals: [proposal(1), proposal(2)] }));
  expect((await row(1)).getByText("來自任務 #3")).toBeInTheDocument();
  await userEvent.click((await row(1)).getByRole("button", { name: "存入" }));
  expect(api.changeNote).toHaveBeenCalledWith("demo", 1, { accept: true });
  await userEvent.click((await row(2)).getByRole("button", { name: "拒絕" }));
  expect(api.deleteNote).toHaveBeenCalledWith("demo", 2);
});

it("does not take one over whose note reads differently now; a deletion has no text to change", async () => {
  open(view({ proposals: [proposal(1, { action: "change", target_text: "舊", stale: true }), proposal(2, { action: "delete" })] }));
  expect((await row(1)).getByRole("button", { name: "存入" })).toBeDisabled();
  expect((await row(1)).getByText(/原條目已變更/)).toBeInTheDocument();
  expect((await row(2)).queryByRole("button", { name: "修改" })).toBeNull();
});

it("changes a note, and keeps the text when the server refuses it", async () => {
  const api = open(view({ notes: [note(5)] }), { changeNote: vi.fn().mockRejectedValue(new ApiRequestError(422, "內容看起來像金鑰或密碼，不能存成筆記")) });
  await userEvent.click((await row(5)).getByRole("button", { name: "修改" }));
  await userEvent.type(screen.getByLabelText("修改內容"), "x");
  await userEvent.click(screen.getByRole("button", { name: "儲存" }));
  expect(api.changeNote).toHaveBeenCalledWith("demo", 5, { text: "筆記 5x" });
  expect((await screen.findByRole("alert")).closest("li")).toContainElement(screen.getByLabelText("修改內容")); // beside it
  expect(screen.getByRole("alert")).toHaveTextContent("像金鑰");
  expect(screen.getByLabelText("修改內容")).toHaveValue("筆記 5x");
});

it("adds a note and empties the field", async () => {
  const api = open(view());
  const field = await screen.findByLabelText(/^新增一條/);
  expect(screen.getByRole("button", { name: "新增筆記" })).toBeDisabled();
  await userEvent.type(field, "用 pnpm");
  await userEvent.click(screen.getByRole("button", { name: "新增筆記" }));
  expect(api.addNote).toHaveBeenCalledWith("demo", "用 pnpm");
  await vi.waitFor(() => expect(field).toHaveValue(""));
});
