// "看差異" of a session's task (specs/claude-session-lines, Task 24).

import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ApiRequestError, createApi } from "../../net/api";
import { SESSION_DEFAULTS } from "../../lib/sessionLine";
import { apply, ready, summary } from "../../test/factories";
import { renderWith, stubApi } from "../../test/render";
import type { TaskChanges } from "../../types/api";
import type { PipelineView } from "../../types/events";
import { GateControls } from "../stage/GateControls";
import { ChangesPanel, diffBlocks } from "./ChangesPanel";
import { PanelsProvider, usePanels } from "./PanelsContext";

const AI: PipelineView = { id: "ai", name: "AI 線", seats: ["lead"], pending_seats: null, is_default: true, route: null, mode: "session", session: SESSION_DEFAULTS, running: null };
const CHANGES: TaskChanges = {
  session_id: "s1", status: "awaiting_approval", error: null, state: "proposed", revision: "r1", kept: true,
  files: [{ path: "a.html", kind: "modified", old_size: 1, new_size: 2, added: 1, removed: 1, cut: true, lines: ["@@ -1 +1 @@", "-old", "+<b>new</b>"] }],
  skipped: { ".env": "受保護的檔案" }, beside: [], agents: [], tests_passed: true, cost_usd: 0.4, budget_usd: 2,
};
const waiting = () => apply(ready({ pipelines: [AI] }), "task:awaiting_approval", { task: summary("t1", "awaiting_approval"), station: "lead", approval: "none" });
const over = () => apply(ready({ pipelines: [AI] }), "task:completed", { task: summary("t1", "done"), done_count: 1, deliverables: [] });
const open = (state = waiting(), changes: Partial<TaskChanges> = {}, more = {}) => {
  const api = stubApi({
    notes: vi.fn().mockResolvedValue({ proposals: [] }), changes: vi.fn().mockResolvedValue({ ...CHANGES, ...changes }), abandon: vi.fn().mockResolvedValue({}), undoChanges: vi.fn().mockResolvedValue({ notes: [] }), ...more });
  renderWith(<ChangesPanel taskId="t1" />, state, { api, projectId: "demo" });
  return api;
};
const click = async (name: string | RegExp) => userEvent.click(await screen.findByRole("button", { name }));

it("shows a file as text and approves what was seen", async () => {
  const api = open();
  const diff = await screen.findByLabelText("a.html 的差異");
  expect(diff).toHaveTextContent("+<b>new</b>");
  expect(diff.querySelector("b")).toBeNull();
  expect(screen.getByText("受保護的檔案", { exact: false })).toBeInTheDocument();
  await click("可以，寫入專案");
  expect(api.approve).toHaveBeenCalledWith("demo", "t1", { revision: "r1" });
  await waitFor(() => expect(screen.getByRole("status")).toHaveFocus());
});

it("gets a long file in full on request", async () => {
  const whole = { ...CHANGES.files[0]!, cut: false, lines: ["+everything"] };
  const api = open(waiting(), {}, { changes: vi.fn().mockResolvedValueOnce(CHANGES).mockResolvedValue({ ...CHANGES, files: [whole] }) });
  await click("內容很長，顯示全部");
  expect(await screen.findByText("+everything")).toBeInTheDocument();
  expect(api.changes).toHaveBeenLastCalledWith("demo", "t1", "a.html");
});

it("sends it back with a note, and with a higher limit only", async () => {
  const api = open();
  await click("重做");
  expect(screen.getByLabelText("哪裡要改？")).toHaveFocus();
  await userEvent.keyboard("標題");
  const limit = screen.getByRole("spinbutton");
  await userEvent.clear(limit);
  await userEvent.type(limit, "1");
  expect(screen.getByRole("button", { name: "送出重做" })).toBeDisabled();
  await userEvent.clear(limit);
  await userEvent.type(limit, "3");
  await click("送出重做");
  expect(api.reject).toHaveBeenCalledWith("demo", "t1", "標題", 3);
});

const proposed = (id: number, over = {}) => ({
  id, text: `筆記 ${id}`, task_id: "t1", created_at: "", updated_at: "", action: "add", target_id: null, target_text: null, stale: false, ...over });

it("takes over only the proposals that are ticked, in the user's words", async () => {
  const notes = vi.fn().mockResolvedValue({ proposals: [proposed(1), proposed(2), proposed(3, { stale: true, action: "change", target_text: "舊" }), proposed(4, { task_id: "t9" })] });
  const api = open(waiting(), {}, { notes });
  const boxes = await screen.findAllByRole("checkbox");
  expect(boxes).toHaveLength(3); // not the one of another task
  boxes.forEach((b) => expect(b).not.toBeChecked());
  expect(boxes[2]).toBeDisabled();
  await userEvent.click(boxes[1]!);
  await userEvent.type(screen.getByLabelText("存入的內容"), "！");
  await click("可以，寫入專案");
  expect(api.approve).toHaveBeenCalledWith("demo", "t1", { revision: "r1", notes: [{ id: 2, text: "筆記 2！" }] });
});

it("lets go of a ticked proposal whose note has changed meanwhile", async () => {
  const notes = vi.fn().mockResolvedValueOnce({ proposals: [proposed(1)] }).mockResolvedValue({ proposals: [proposed(1, { stale: true, action: "change", target_text: "舊" })] });
  const approve = vi.fn().mockRejectedValueOnce(new ApiRequestError(409, "已經變更")).mockResolvedValue({});
  open(waiting(), {}, { notes, approve });
  await userEvent.click(await screen.findByRole("checkbox"));
  await click("可以，寫入專案");
  await waitFor(() => expect(screen.getByRole("checkbox")).not.toBeChecked());
  await click("可以，寫入專案");
  expect(approve).toHaveBeenLastCalledWith("demo", "t1", { revision: "r1" });
});

it("asks before giving up", async () => {
  const api = open();
  await click("放棄");
  expect(api.abandon).not.toHaveBeenCalled();
  await userEvent.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: "放棄" }));
  expect(api.abandon).toHaveBeenCalledWith("demo", "t1");
});

it("says why nothing was written and keeps the decision open", async () => {
  open(waiting(), {}, { approve: vi.fn().mockRejectedValue(new ApiRequestError(409, "這些檔案又被改過：a.html")) });
  await click("可以，寫入專案");
  expect(await screen.findByRole("alert")).toHaveTextContent("這些檔案又被改過：a.html");
  await waitFor(() => expect(screen.getByRole("button", { name: "可以，寫入專案" })).toBeEnabled());
});

it("undoes what was written, and names the notes that stay", async () => {
  const api = open(over(), { status: "done", state: "applied" }, { undoChanges: vi.fn().mockResolvedValue({ notes: [{ id: 1, text: "用 pnpm" }] }) });
  expect(await screen.findByRole("status")).toHaveTextContent("已經寫入專案");
  expect(screen.queryByRole("button", { name: "可以，寫入專案" })).toBeNull();
  await click("復原這些修改");
  await userEvent.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: "復原" }));
  expect(api.undoChanges).toHaveBeenCalledWith("demo", "t1");
  expect(await screen.findByText("用 pnpm")).toBeInTheDocument();
});

it("names old files kept beside their place; an old task has only its list", async () => {
  const { lines: _, cut: __, ...file } = CHANGES.files[0]!;
  open(over(), { status: "done", state: "undone", beside: ["a.html.ala-old-1"], kept: false, files: [file] });
  expect(await screen.findByText("a.html.ala-old-1")).toBeInTheDocument();
  expect(screen.getByText(/只留下檔案清單/)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /a.html/ })).toBeNull();
});

it("the desk opens it and shows the server's own reason", async () => {
  const Shown = () => <output>{JSON.stringify(usePanels().panel)}</output>;
  const api = stubApi({ approve: vi.fn().mockRejectedValue(new ApiRequestError(409, "這些檔案又被改過")) });
  const state = waiting();
  renderWith(<PanelsProvider><GateControls gate={state.awaiting.t1!} /><Shown /></PanelsProvider>, state, { api, projectId: "demo", mode: "live" });
  await click("可以");
  expect(await screen.findByRole("alert")).toHaveTextContent("這些檔案又被改過");
  await click("看差異");
  expect(screen.getByText('{"kind":"changes","taskId":"t1"}')).toBeInTheDocument();
});

it("puts neighbouring lines of a kind together", () => {
  expect(diffBlocks(["@@", "+a", "+b", " c"])).toEqual([{ kind: "at", text: "@@" }, { kind: "add", text: "+a\n+b" }, { kind: "same", text: " c" }]);
});

it("a refusal carries the files in the way", async () => {
  const api = createApi(async () => new Response(JSON.stringify({ detail: "x", conflicts: ["a"] }), { status: 409, headers: { "Content-Type": "application/json" } }));
  await expect(api.approve("p", "t", { revision: "r" })).rejects.toMatchObject({ status: 409, conflicts: ["a"] });
});

it("offers no 復原 for a task whose old files are no longer kept", async () => {
  open(over(), { status: "done", state: "applied", kept: false });
  expect(await screen.findByText("也不能再從這裡復原", { exact: false })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "復原這些修改" })).toBeNull();
});
