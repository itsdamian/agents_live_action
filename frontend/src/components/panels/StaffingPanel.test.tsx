import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ApiRequestError } from "../../net/api";
import { ready } from "../../test/factories";
import { fakeReplay, renderWith, stubApi } from "../../test/render";
import { PanelsProvider, usePanels } from "./PanelsContext";
import { StaffingPanel } from "./StaffingPanel";

const DESIGNER = { id: "designer", reason: "有前端畫面。", display_name: "設計師", duty: "定畫面", kind: "make", look: "beret", prompt: "你是設計師。" };
const SEATS = [{ id: "pm", reason: "拆需求" }, DESIGNER, { id: "swe", reason: "寫程式" }, { id: "qa", reason: "測試" }];
const view = (over = {}) => ({
  proposal_id: "s1", status: "awaiting_review", phase: null, proposal: { summary: "看到前端。", seats: SEATS }, errors: [], fallback: false, ...over,
});

function Host() {
  const panels = usePanels();
  return panels.panel ? <StaffingPanel /> : <p>closed</p>;
}

function mount(over: Record<string, unknown> = {}, env = {}) {
  const api = stubApi({
    openStaffing: vi.fn().mockResolvedValue({ proposal_id: "s1" }),
    startStaffing: vi.fn().mockResolvedValue({ proposal_id: "s1" }),
    staffing: vi.fn().mockResolvedValue(view()),
    decideStaffing: vi.fn().mockResolvedValue({ ...view({ status: "applied" }), effective: "now", decision_used: true }),
    ...over,
  });
  renderWith(<PanelsProvider initial={{ kind: "staffing" }}><Host /></PanelsProvider>, ready(), { api, projectId: "demo", ...env });
  return api;
}
const click = (name: string | RegExp) => userEvent.click(screen.getByRole("button", { name }));
const cards = async () => within(await screen.findByRole("list", { name: "建議的座位" })).getAllByRole("listitem");
const sent = (api: ReturnType<typeof mount>) => vi.mocked(api.decideStaffing).mock.calls[0]![2] as unknown as { proposal: { seats: Record<string, unknown>[] } };

describe("StaffingPanel (F15)", () => {
  it("starts, follows the phases and shows the proposal", async () => {
    const api = mount({
      openStaffing: vi.fn().mockResolvedValue({ proposal_id: null }),
      staffing: vi.fn().mockResolvedValueOnce(view({ status: "running", phase: "propose", proposal: null })).mockResolvedValue(view()),
    });
    await userEvent.click(await screen.findByRole("button", { name: "開始評估" }));
    expect(await screen.findByText("正在想編制…")).toBeInTheDocument();
    const list = await cards();
    expect(list).toHaveLength(4);
    expect(list[1]).toHaveTextContent("2. 設計師做事新同事定畫面有前端畫面。");
    expect(list[1]).toHaveAttribute("data-new");
    expect(list[0]).not.toHaveAttribute("data-new");
    expect(screen.getByRole("heading", { name: "建議的編制（4 個座位）" })).toHaveFocus();
    expect(api.startStaffing).toHaveBeenCalledTimes(1);
  });

  it("accepts what was changed: order, fields, model, removed and added seats", async () => {
    const api = mount();
    await cards();
    await click("設計師 往後");
    expect(screen.getByRole("button", { name: "設計師 往後" })).toHaveFocus();
    await click("移除 QA");
    await click("修改 設計師");
    await userEvent.clear(screen.getByLabelText(/^名字/));
    await userEvent.type(screen.getByLabelText(/^名字/), "美術");
    await userEvent.selectOptions(screen.getByLabelText("模型"), "mock");
    await click("修改 美術");
    await click("加一位新同事");
    expect(screen.getByLabelText(/^名字/)).toHaveFocus();
    await userEvent.type(screen.getByLabelText(/^名字/), "審稿");
    await click("加入 QA");
    await click("接受這個編制");
    expect(await screen.findByText("closed")).toBeInTheDocument();
    expect(screen.getByText("新編制已經上工。")).toBeInTheDocument();
    const { seats } = sent(api).proposal;
    expect(seats.map((s) => s.id)).toEqual(["pm", "swe", "designer", "agent-01", "qa"]);
    expect(seats[2]).toEqual({ ...DESIGNER, display_name: "美術", llm: "mock" });
    expect(seats[0]).toEqual(SEATS[0]);
  });

  it("keeps the changes and shows a refusal at its seat", async () => {
    const decideStaffing = vi.fn().mockRejectedValue(new ApiRequestError(422, "修改後的提案不合格。", [
      { field: "seats[1].duty", message: "職責要填" }, { field: "seats", message: "至少一席是 make" }]));
    mount({ decideStaffing });
    await cards();
    await click("修改 設計師");
    await userEvent.clear(screen.getByLabelText(/^負責什麼/));
    await click("修改 設計師");
    await click("接受這個編制");
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("至少一席是 make");
    expect(alert).toHaveTextContent("有 1 個座位要修改");
    expect(alert).toHaveFocus();
    expect(screen.getByLabelText(/^負責什麼/)).toHaveAccessibleDescription("職責要填");
    // The message goes with its seat.
    await click("設計師 往前");
    expect((await cards())[0]).toHaveTextContent("職責要填");
    expect(screen.queryByText("至少一席是 make")).not.toBeInTheDocument();
  });

  it("rejects without sending the changes", async () => {
    const api = mount();
    await cards();
    await click("退回");
    expect(await screen.findByText("提案已退回，編制沒有改變。")).toBeInTheDocument();
    expect(api.decideStaffing).toHaveBeenCalledWith("demo", "s1", { action: "reject" });
  });

  it("says what really happened when an earlier accept had taken effect", async () => {
    mount({ decideStaffing: vi.fn().mockResolvedValue({ ...view({ status: "applied" }), effective: "now", decision_used: false }) });
    await cards();
    await click("退回");
    expect(await screen.findByText(/先前的接受已經生效/)).toBeInTheDocument();
    expect(screen.queryByText(/編制沒有改變/)).not.toBeInTheDocument();
  });

  it("shows a new colleague's instructions without opening the form, and warns when nobody checks", async () => {
    mount();
    await cards();
    expect(screen.getByRole("group", { name: "給 設計師 的指示" })).toHaveTextContent("給他的指示（6 字）你是設計師。");
    expect(screen.queryByText(/沒有把關的同事/)).not.toBeInTheDocument();
    await click("移除 QA");
    expect(screen.getByText(/沒有把關的同事/)).toBeInTheDocument();
  });

  it("marks a fallback and stops at six seats", async () => {
    mount({ staffing: vi.fn().mockResolvedValue(view({ fallback: true })) });
    await cards();
    expect(screen.getByText(/這是預設編制/)).toBeInTheDocument();
    for (let i = 0; i < 4; i++) await click("加一位新同事");
    expect(await cards()).toHaveLength(6);
    expect(screen.getByRole("button", { name: "加一位新同事" })).toHaveAttribute("aria-disabled", "true");
  });

  it("says when it was decided elsewhere", async () => {
    mount({
      staffing: vi.fn().mockResolvedValueOnce(view()).mockResolvedValue(view({ status: "applied" })),
      decideStaffing: vi.fn().mockRejectedValue(new ApiRequestError(409, "這份提案現在不能決定。")),
    });
    await cards();
    await click("接受這個編制");
    await screen.findByText("這份提案已經在別的地方被接受並套用了，你在這裡的修改沒有用上。");
    await waitFor(() => expect(screen.getByRole("alert")).toHaveFocus());
    expect(screen.getByRole("button", { name: "再評估一次" })).toBeInTheDocument();
  });

  it("shows why it can not start, and a failure", async () => {
    mount({
      openStaffing: vi.fn().mockResolvedValue({ proposal_id: null }),
      startStaffing: vi.fn().mockRejectedValueOnce(new ApiRequestError(409, "預算已經用完")).mockResolvedValue({ proposal_id: "s1" }),
      staffing: vi.fn().mockResolvedValue(view({ status: "failed", proposal: null, errors: [{ field: "", message: "評估失敗，詳情請看後端日誌。" }] })),
    });
    await userEvent.click(await screen.findByRole("button", { name: "開始評估" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("預算已經用完");
    await click("開始評估");
    await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("評估失敗"));
  });

  it("replay mode explains itself", () => {
    mount({}, { mode: "replay", replay: fakeReplay() });
    expect(screen.getByText(/回放模式沒有後端/)).toBeInTheDocument();
  });
});
