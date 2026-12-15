import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { vi } from "vitest";
import { agent, apply, mockEff, ready, snapshot, summary } from "../../test/factories";
import { StaticFactoryProvider } from "../../state/FactoryProvider";
import { factoryReducer, initialState, type FactoryState } from "../../state/reducer";
import type { AgentView, Look } from "../../types/events";
import { LOOKS } from "../../types/events";
import { Avatar } from "./Avatar";
import { Stage } from "./Stage";
import { Tray } from "./Tray";

function renderStage(state: FactoryState, props: Parameters<typeof Stage>[0] = {}) {
  return render(
    <StaticFactoryProvider state={state}>
      <Stage {...props} />
    </StaticFactoryProvider>,
  );
}
const deskIds = (c: HTMLElement) => [...c.querySelectorAll("[data-desk]")].map((e) => e.getAttribute("data-desk"));
const deskEl = (c: HTMLElement, id: string) => c.querySelector<HTMLElement>(`[data-desk="${id}"]`)!;

function lineup(seats: string[], extra: AgentView[] = []): FactoryState {
  const agents = [...snapshot().agents, ...extra];
  return ready({ agents, pipelines: [{ id: "main", name: "主線", seats, pending_seats: null }] });
}

describe("Stage", () => {
  it("draws one desk per seat in seat order, between the two trays", () => {
    const { container } = renderStage(lineup(["pm", "designer", "swe", "qa"], [agent("designer", { builtin: false })]));
    expect(deskIds(container)).toEqual(["pm", "designer", "swe", "qa"]);
    const kinds = [...container.querySelectorAll("[data-kind], [data-desk]")].map((e) => e.getAttribute("data-kind") ?? "desk");
    expect(kinds).toEqual(["inbox", "desk", "desk", "desk", "desk", "outbox"]);
  });

  it("follows a reordered lineup and ignores agents that sit on the bench", () => {
    const { container } = renderStage(lineup(["qa", "pm"]));
    expect(deskIds(container)).toEqual(["qa", "pm"]);
  });

  it("exposes each desk's state in data-state", () => {
    let s = lineup(["pm", "swe", "qa"]);
    s = apply(s, "station:update", { station: "pm", status: "working", task: summary() }, 1);
    s = apply(s, "station:update", { station: "swe", status: "rework", task: summary("t1", "in_progress", 1) }, 2);
    s = apply(s, "task:awaiting_approval", { task: summary("t1", "awaiting_approval"), station: "qa", approval: "after_qa" }, 3);
    const { container } = renderStage(s);
    expect(deskEl(container, "pm").dataset.state).toBe("working");
    expect(deskEl(container, "swe").dataset.state).toBe("reject");
    expect(deskEl(container, "qa").dataset.state).toBe("waiting");
  });

  it("shows idle desks as 打瞌睡中 with the duty in the bubble", () => {
    const { container } = renderStage(lineup(["pm"]));
    const d = deskEl(container, "pm");
    expect(within(d).getByText("打瞌睡中")).toBeInTheDocument();
    expect(within(d).getByText("do things")).toBeInTheDocument();
    expect(d).toHaveAccessibleName("PM：打瞌睡中");
  });

  it("shows queue, done and failed counts on the trays", () => {
    // The trays show history_counts (§6.3a point 7), the same numbers as the note wall.
    const s = ready({
      pipeline: { ...snapshot().pipeline, queue_size: 4, done_count: 7, failed_count: 2 },
      history_counts: { pending: 4, in_progress: 0, awaiting_approval: 0, done: 7, failed: 2 },
    });
    renderStage(s);
    expect(screen.getByTestId("inbox-count")).toHaveTextContent("4");
    expect(screen.getByTestId("outbox-count")).toHaveTextContent("7");
    expect(screen.getByText("失敗 2")).toBeInTheDocument();
  });

  it("leaves 連線中… once loading failed, and shows why", () => {
    const s = factoryReducer(initialState(null), { type: "connection", status: "error", reason: "找不到 replay：ghost" });
    renderStage(s);
    expect(screen.queryByText("連線中…")).toBeNull();
    expect(screen.getByText("找不到 replay：ghost")).toBeInTheDocument();
  });

  it("says so when there are no seats yet", () => {
    renderStage(ready({ agents: [], pipelines: [] }));
    expect(screen.getByText("還沒有座位")).toBeInTheDocument();
  });

  it("renders the × only when a remove handler is given, and calls it with the desk id", async () => {
    const { container, unmount } = renderStage(lineup(["pm", "swe"]));
    expect(container.querySelectorAll("button")).toHaveLength(0);
    unmount();
    const onRemove = vi.fn();
    renderStage(lineup(["pm", "swe"]), { onRemoveAgent: onRemove });
    await userEvent.click(screen.getByRole("button", { name: "請 SWE 離開" }));
    expect(onRemove).toHaveBeenCalledWith("swe", "main");
  });

  it("marks the floor compact for 8 seats and for a 375 px viewport", () => {
    const eight = ["pm", "swe", "qa", "a1", "a2", "a3", "a4", "a5"];
    const extra = eight.slice(3).map((id) => agent(id, { builtin: false }));
    const { container } = renderStage(lineup(eight, extra));
    expect(container.querySelector("[data-floor]")).toHaveAttribute("data-compact");
    expect((container.querySelector("[data-floor]") as HTMLElement).style.getPropertyValue("--desk-w")).toBe("120px");
  });

  it("reacts to viewport changes", () => {
    const original = window.innerWidth;
    try {
      window.innerWidth = 375;
      const { container } = renderStage(lineup(["pm", "swe", "qa"]));
      const floor = () => container.querySelector("[data-floor]") as HTMLElement;
      expect(floor().style.getPropertyValue("--desk-w")).toBe("146px");
      act(() => {
        window.innerWidth = 1280;
        window.dispatchEvent(new Event("resize"));
      });
      expect(floor().style.getPropertyValue("--desk-w")).toBe("166px");
    } finally {
      window.innerWidth = original;
    }
  });
});

describe("model badge (D21)", () => {
  const eff = (model: string, reason: AgentView["effective_llm"]["mock_reason"], provider: "mock" | "anthropic" = "anthropic") =>
    ({ provider, model, source: "agent" as const, mock_reason: reason });
  const badgeOf = (c: HTMLElement, id: string) => deskEl(c, id).querySelector<HTMLElement>("[data-model]")!;

  it("shows Opus / Sonnet / Haiku / Fable / Mock", () => {
    const agents = [
      agent("pm", { effective_llm: eff("claude-opus-5-5", null) }),
      agent("swe", { effective_llm: eff("claude-sonnet-5-5", null) }),
      agent("qa", { effective_llm: eff("claude-haiku-5-5", null) }),
      agent("a1", { builtin: false, effective_llm: eff("claude-fable-5-2", null) }),
      agent("a2", { builtin: false, effective_llm: mockEff() }),
    ];
    const s = ready({ agents, pipelines: [{ id: "main", name: "m", seats: agents.map((a) => a.id), pending_seats: null }] });
    const { container } = renderStage(s);
    expect(["pm", "swe", "qa", "a1", "a2"].map((id) => badgeOf(container, id).textContent)).toEqual(["Opus", "Sonnet", "Haiku", "Fable", "Mock"]);
  });

  it("explains a forced or key-less Mock, but not a chosen Mock", () => {
    const agents = [
      agent("pm", { effective_llm: { ...mockEff("force_mock"), source: "agent" } }),
      agent("swe", { effective_llm: { ...mockEff("missing_key"), source: "agent" } }),
      agent("qa", { effective_llm: mockEff("configured_mock") }),
    ];
    const s = ready({ agents, pipelines: [{ id: "main", name: "m", seats: ["pm", "swe", "qa"], pending_seats: null }] });
    const { container } = renderStage(s);
    expect(badgeOf(container, "pm")).toHaveAttribute("data-hint", "force_mock");
    expect(badgeOf(container, "pm").title).toContain("強制");
    expect(badgeOf(container, "swe")).toHaveAttribute("data-hint", "missing_key");
    expect(badgeOf(container, "swe").title).toContain("金鑰");
    expect(badgeOf(container, "qa")).not.toHaveAttribute("data-hint");
    expect(badgeOf(container, "qa").title).toBe("mock-model");
  });

  it("follows llm:updated", () => {
    let s = lineup(["pm", "swe", "qa"]);
    const opus = agent("qa", { llm: { provider: "anthropic", model: "claude-opus-5-5" }, effective_llm: eff("claude-opus-5-5", null) });
    s = apply(s, "llm:updated", { project_llm: "mock", agents: [agent("pm"), agent("swe"), opus], effective: "now" });
    const { container } = renderStage(s);
    expect(badgeOf(container, "qa").textContent).toBe("Opus");
    expect(badgeOf(container, "pm").textContent).toBe("Mock");
  });
});

describe("execution desk (kind run)", () => {
  const sandbox = agent("runner", {
    display_name: "Runner", duty: "跑建置與測試", kind: "run", look: "visor", builtin: false,
    effective_llm: { provider: "sandbox", model: "golang:1.27-bookworm", source: "execution", mock_reason: null },
  });
  const phase = (state: FactoryState, text: string, ph: "intake" | "exec" | "verdict" = "exec", passed: boolean | null = null, step = 2, now = 5) =>
    apply(state, "agent:phase", { task_id: "t1", station: "runner", step, of: 3, phase: ph, text, passed, rework_target: null }, now);
  const start = () =>
    apply(lineup(["pm", "swe", "runner", "qa"], [sandbox]), "station:update", { station: "runner", status: "working", task: summary() }, 1);

  it("wears a 沙盒 badge with the image in its title instead of a model name", () => {
    const { container } = renderStage(lineup(["pm", "swe", "runner", "qa"], [sandbox]));
    const badge = deskEl(container, "runner").querySelector<HTMLElement>("[data-model]")!;
    expect(badge).toHaveTextContent("沙盒");
    expect(badge).toHaveAttribute("title", "在沙盒裡執行（映像檔 golang:1.27-bookworm）");
    expect(badge).toHaveAccessibleName("執行環境：沙盒（golang:1.27-bookworm）");
    expect(badge).not.toHaveAttribute("data-hint");
    expect(deskEl(container, "runner").querySelector("svg")).toHaveAttribute("data-look", "visor");
  });

  it("shows each command's progress in the bubble and 沙盒執行中 on the status line", () => {
    let s = start();
    s = phase(s, "收到 3 個檔案", "intake", null, 1, 2);
    s = phase(s, "準備沙盒…", "exec", null, 2, 3);
    s = phase(s, "執行 `gofmt -l .`（1/4）", "exec", null, 2, 4);
    const { container, rerender } = renderStage(s);
    const d = deskEl(container, "runner");
    expect(within(d).getByText("執行 `gofmt -l .`（1/4）")).toBeInTheDocument();
    expect(within(d).getByText("沙盒執行中")).toBeInTheDocument();
    expect(d).toHaveAccessibleName("Runner：沙盒執行中");
    s = phase(s, "執行 `go test ./...`（4/4）", "exec", null, 2, 6);
    rerender(<StaticFactoryProvider state={s}><Stage /></StaticFactoryProvider>);
    expect(within(deskEl(container, "runner")).getByText("執行 `go test ./...`（4/4）")).toBeInTheDocument();
  });

  it("goes back to 工作中 once the command loop is over (the verdict is not an exec phase)", () => {
    let s = phase(start(), "執行 `go test ./...`（4/4）", "exec", null, 2, 3);
    s = phase(s, "檢查通過", "verdict", true, 3, 4);
    const { container } = renderStage(s);
    const d = deskEl(container, "runner");
    expect(within(d).queryByText("沙盒執行中")).toBeNull();
    expect(within(d).getByText("檢查通過")).toBeInTheDocument();
  });

  it("verdict 通過: the desk finishes and cheers when the task completes, like a check seat", () => {
    let s = phase(start(), "檢查通過", "verdict", true, 3, 3);
    s = apply(s, "station:update", { station: "runner", status: "done", task: summary(), success: true, error: null, execution_time: 1 }, 4);
    const { container } = renderStage(s);
    expect(deskEl(container, "runner").dataset.state).toBe("idle");
    s = apply(s, "task:completed", { task: summary("t1", "done"), done_count: 1, deliverables: [] }, 5);
    const { container: after } = renderStage(s);
    expect(deskEl(after, "runner").dataset.state).toBe("cheer");
  });

  it("verdict 退件: the maker that is sent back sits in 被退件了 and the runner shows the target", () => {
    let s = phase(start(), "退件 → SWE", "verdict", false, 3, 3);
    s = apply(s, "station:update", { station: "runner", status: "done", task: summary(), success: true, error: null, execution_time: 1 }, 4);
    s = apply(s, "station:update", { station: "swe", status: "rework", task: summary("t1", "in_progress", 1) }, 5);
    const { container } = renderStage(s);
    expect(deskEl(container, "swe").dataset.state).toBe("reject");
    expect(within(deskEl(container, "swe")).getByText("被退件了")).toBeInTheDocument();
    expect(deskEl(container, "runner").dataset.state).not.toBe("cheer");
  });
});

describe("Avatar", () => {
  it("renders seven distinct looks", () => {
    const html = LOOKS.map((look: Look) => {
      const { container, unmount } = render(<Avatar look={look} color="#FFC83D" state="idle" />);
      const svg = container.querySelector("svg")!;
      expect(svg).toHaveAttribute("data-look", look);
      expect(svg).toHaveAttribute("aria-hidden", "true");
      const out = svg.innerHTML;
      unmount();
      return out;
    });
    expect(LOOKS).toHaveLength(7);
    expect(new Set(html).size).toBe(7);
  });

  it("uses the agent colour for the body, screen and arms", () => {
    const { container } = render(<Avatar look="cap" color="#123456" state="working" />);
    expect(container.querySelectorAll('[fill="#123456"]').length).toBeGreaterThanOrEqual(4);
  });
});

describe("Tray", () => {
  it("is a plain group without onOpen and a button with it", async () => {
    const { rerender } = render(<Tray kind="outbox" count={3} />);
    expect(screen.queryByRole("button")).toBeNull();
    const onOpen = vi.fn();
    rerender(<Tray kind="outbox" count={3} onOpen={onOpen} />);
    await userEvent.click(screen.getByRole("button", { name: "完成：3 張，開啟便條牆" }));
    expect(onOpen).toHaveBeenCalledTimes(1);
  });

  it("puts the failed count in the accessible name exactly when it is shown (Task 26a)", () => {
    const { rerender } = render(<Tray kind="outbox" count={7} failed={2} onOpen={() => {}} />);
    expect(screen.getByText("失敗 2")).toBeInTheDocument();
    expect(screen.getByRole("button")).toHaveAccessibleName("完成：7 張，失敗 2，開啟便條牆");
    rerender(<Tray kind="outbox" count={7} failed={2} />);
    expect(screen.getByRole("group")).toHaveAccessibleName("完成：7 張，失敗 2");
    rerender(<Tray kind="outbox" count={7} failed={0} onOpen={() => {}} />);
    expect(screen.queryByText(/失敗/)).toBeNull();
    expect(screen.getByRole("button")).toHaveAccessibleName("完成：7 張，開啟便條牆");
    rerender(<Tray kind="inbox" count={4} failed={3} />);
    expect(screen.getByRole("group")).toHaveAccessibleName("待辦：4 張");
  });
});
