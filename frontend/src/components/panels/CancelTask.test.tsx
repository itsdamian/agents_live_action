import { act, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { vi } from "vitest";
import { ApiRequestError } from "../../net/api";
import { apply, ready } from "../../test/factories";
import { renderWith, stubApi } from "../../test/render";
import { CancelTask } from "./CancelTask";
import { Sheet } from "./Sheet";

const db = () => ({ ...ready(), taskStore: "db" as const });
const mount = (over: Record<string, unknown> = {}, props = {}, env = {}, state = db()) => {
  const api = stubApi(over);
  const onCancelled = vi.fn();
  renderWith(<CancelTask taskId="t1" title="加登入頁" ranBefore={false} onCancelled={onCancelled} {...props} />, state, { api, projectId: "demo", ...env });
  return { api, onCancelled };
};
const button = () => screen.getByRole("button", { name: /加登入頁/ });

it("asks first, and 先不要 leaves the task alone", async () => {
  const { api } = mount();
  await userEvent.click(button());
  await userEvent.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: "先不要" }));
  expect(screen.queryByRole("alertdialog")).toBeNull();
  expect(api.cancelTask).not.toHaveBeenCalled();
});

it("removes a task that never ran", async () => {
  const { api, onCancelled } = mount({ cancelTask: vi.fn().mockResolvedValue({ task: null }) });
  await userEvent.click(button());
  const dialog = screen.getByRole("alertdialog");
  expect(dialog).toHaveTextContent("無法復原");
  await userEvent.click(within(dialog).getByRole("button", { name: "取消任務" }));
  expect(api.cancelTask).toHaveBeenCalledWith("demo", "t1");
  expect(await screen.findByText("已取消「加登入頁」。")).toBeInTheDocument();
  expect(onCancelled).toHaveBeenCalledWith(true);
});

it("calls off a rerun, keeping the task", async () => {
  const { onCancelled } = mount({ cancelTask: vi.fn().mockResolvedValue({ task: { id: "t1" } }) }, { ranBefore: true });
  await userEvent.click(button());
  const dialog = screen.getByRole("alertdialog");
  expect(dialog).toHaveTextContent("執行紀錄都會留著");
  await userEvent.click(within(dialog).getByRole("button", { name: "取消重跑" }));
  expect(await screen.findByText("已取消重跑「加登入頁」。")).toBeInTheDocument();
  expect(onCancelled).toHaveBeenCalledWith(false);
});

/** A panel whose card leaves when `gone` is called. */
function inSheet(cancelTask: ReturnType<typeof vi.fn>) {
  let gone = () => {};
  function Wall() {
    const [there, setThere] = useState(true);
    gone = () => setThere(false);
    return (
      <Sheet title="便條牆" onClose={() => {}}>
        {there && <CancelTask taskId="t1" title="加登入頁" ranBefore={false} onCancelled={() => setThere(false)} />}
        <CancelTask taskId="t2" title="另一張" ranBefore={false} />
      </Sheet>
    );
  }
  const { container } = renderWith(<Wall />, db(), { api: stubApi({ cancelTask }), projectId: "demo" });
  return { sheet: () => container.querySelector("[data-sheet]"), leave: () => act(() => gone()) };
}
const confirm = async () => {
  await userEvent.click(button());
  await userEvent.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: "取消任務" }));
};

describe("focus when the card goes", () => {
  it("moves to the panel after a cancel", async () => {
    const { sheet } = inSheet(vi.fn().mockResolvedValue({ task: null }));
    await confirm();
    await screen.findByText("已取消「加登入頁」。");
    expect(sheet()).toHaveFocus();
  });

  it("moves to the panel when the task had just started", async () => {
    const { sheet, leave } = inSheet(vi.fn().mockRejectedValue(new ApiRequestError(409, "已經開始")));
    await confirm();
    await screen.findByRole("alert");
    expect(button()).toHaveFocus();
    leave();
    expect(sheet()).toHaveFocus();
  });

  it("moves to the panel when it goes while the question is open", async () => {
    const { sheet, leave } = inSheet(vi.fn());
    await userEvent.click(button());
    leave();
    expect(sheet()).toHaveFocus();
  });

  it("stays in another card's question", async () => {
    let answer = (_: unknown) => {};
    inSheet(vi.fn().mockReturnValue(new Promise((r) => { answer = r; })));
    await confirm();
    await userEvent.click(screen.getByRole("button", { name: /另一張/ }));
    await act(async () => answer({ task: null }));
    expect(screen.queryByRole("button", { name: /加登入頁/ })).toBeNull();
    expect(within(screen.getByRole("alertdialog")).getByRole("button", { name: "先不要" })).toHaveFocus();
  });
});

it("says why when it has just started", async () => {
  const { onCancelled } = mount({ cancelTask: vi.fn().mockRejectedValue(new ApiRequestError(409, "這張任務已經開始或結束了，不能取消")) });
  await userEvent.click(button());
  await userEvent.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: "取消任務" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("已經開始或結束");
  expect(onCancelled).not.toHaveBeenCalled();
  expect(button()).toHaveFocus();
});

it("is not offered in replay or file mode", () => {
  mount({}, {}, { mode: "replay" });
  mount({}, {}, {}, { ...ready(), taskStore: "file" as const } as never);
  expect(screen.queryByRole("button", { name: /加登入頁/ })).toBeNull();
});

describe("task:cancelled", () => {
  const task = { id: "t1", title: "加登入頁", priority: "medium" as const, status: "pending" as const, rework_count: 0 };
  const counts = { pending: 2, in_progress: 0, awaiting_approval: 0, done: 5, failed: 1 };

  it("takes the task and its note away and corrects the numbers", () => {
    const before = apply(db(), "task:created", { task, queue_size: 3 });
    const s = apply(before, "task:cancelled", { task_id: "t1", task: null, queue_size: 2, history_counts: counts });
    expect(s.tasks.t1).toBeUndefined();
    expect(s.notes.t1).toBeUndefined();
    expect([s.queueSize, s.historyCounts, s.counters.completed, s.counters.failed, s.cancelled]).toEqual([2, counts, 5, 1, before.cancelled + 1]);
  });

  it("puts a task back to its earlier result", () => {
    const s = apply(db(), "task:cancelled", { task_id: "t1", task: { ...task, status: "done" as const }, queue_size: 0, history_counts: counts });
    expect(s.tasks.t1!.status).toBe("done");
  });
});
