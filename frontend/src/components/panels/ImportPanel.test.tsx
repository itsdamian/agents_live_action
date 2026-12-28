import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ApiRequestError } from "../../net/api";
import { ready } from "../../test/factories";
import { fakeReplay, renderWith, stubApi } from "../../test/render";
import { ImportPanel, POLL_MS } from "./ImportPanel";
import { PanelsProvider, usePanels } from "./PanelsContext";

const STATS = { files: 3, bytes: 2048, skipped: { excluded: 1, link: 1 } };
const answer = (status: string, over = {}) => ({ status, project_id: "x", stats: null, ...over });

function Host() {
  const panels = usePanels();
  return panels.panel ? <><ImportPanel /><button onClick={panels.close}>關掉</button></> : <p>closed</p>;
}

function mount(over: Record<string, unknown> = {}, dirs: string[] = ["Demo App", "team"]) {
  const api = stubApi({
    localDirs: vi.fn().mockResolvedValue({ enabled: true, dirs }),
    startImport: vi.fn().mockResolvedValue({ import_id: "i1" }),
    importStatus: vi.fn().mockResolvedValue(answer("done", { stats: STATS })),
    ...over,
  });
  const env = { api, projectId: "demo", selectProject: vi.fn(), refreshProjects: vi.fn().mockResolvedValue(undefined) };
  renderWith(<PanelsProvider initial={{ kind: "import" }}><Host /></PanelsProvider>, ready(), env);
  return { ...env, api };
}
const submit = () => userEvent.click(screen.getByRole("button", { name: "開始匯入" }));

describe("ImportPanel (F14)", () => {
  it("imports a local folder, then switches to the new project", async () => {
    const { api, selectProject, refreshProjects } = mount();
    expect(await screen.findByLabelText("專案 id")).toHaveValue("demo-app");
    await userEvent.selectOptions(screen.getByLabelText("資料夾"), "team");
    await userEvent.type(screen.getByLabelText("裡面的子路徑（選填）"), "web/");
    expect(screen.getByLabelText("專案 id")).toHaveValue("web");
    await submit();
    expect(await screen.findByText("專案「web」匯入完成：3 個檔案，2.0 KB，略過 2 項。")).toBeInTheDocument();
    expect(api.startImport).toHaveBeenCalledWith({ project_id: "web", source: { type: "local", path: "team/web" } });
    expect(refreshProjects.mock.invocationCallOrder[0]!).toBeLessThan(selectProject.mock.invocationCallOrder[0]!);
    expect(selectProject).toHaveBeenCalledWith("web");
    expect(screen.getByText("closed")).toBeInTheDocument();
  });

  it("imports from GitHub with a branch and an id of one's own", async () => {
    const { api } = mount();
    await userEvent.click(await screen.findByRole("radio", { name: "GitHub 公開 repo" }));
    await userEvent.type(screen.getByLabelText("網址"), "https://github.com/octocat/Hello-World");
    expect(screen.getByLabelText("專案 id")).toHaveValue("hello-world");
    await userEvent.type(screen.getByLabelText("分支或標籤（選填）"), "dev");
    await userEvent.clear(screen.getByLabelText("專案 id"));
    await userEvent.type(screen.getByLabelText("專案 id"), "mine");
    await submit();
    await waitFor(() => expect(api.startImport).toHaveBeenCalledWith({
      project_id: "mine", source: { type: "github", url: "https://github.com/octocat/Hello-World", ref: "dev" } }));
  });

  it("explains a mistake at its field without asking the server", async () => {
    const { api } = mount({}, []);
    expect(await screen.findByRole("radio", { name: "本機資料夾" })).toBeDisabled();
    expect(screen.getByText(/匯入資料夾是空的/)).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("網址"), "http://github.com/o/r");
    await submit();
    expect(screen.getByRole("alert")).toHaveTextContent("只接受 https://github.com/");
    expect(screen.getByLabelText("網址")).toHaveFocus();
    await userEvent.clear(screen.getByLabelText("網址"));
    await userEvent.type(screen.getByLabelText("網址"), "https://github.com/o/r");
    await userEvent.type(screen.getByLabelText("專案 id"), "/");
    await submit();
    expect(screen.getByLabelText("專案 id")).toHaveFocus();
    expect(api.startImport).not.toHaveBeenCalled();
  });

  it("keeps the form when the server refuses or the import fails", async () => {
    const { selectProject } = mount({
      startImport: vi.fn().mockRejectedValueOnce(new ApiRequestError(409, "已經有這個專案了。")).mockResolvedValue({ import_id: "i1" }),
      importStatus: vi.fn().mockResolvedValue(answer("failed", { error: "檔案太多，上限是 5000 個。" })),
    });
    await screen.findByLabelText("專案 id");
    await submit();
    expect(await screen.findByRole("alert")).toHaveTextContent("已經有這個專案了。");
    await waitFor(() => expect(screen.getByLabelText("專案 id")).toHaveFocus());
    expect(screen.getByLabelText("專案 id")).toHaveAttribute("aria-invalid", "true");
    await submit();
    expect(await screen.findByRole("alert")).toHaveTextContent("檔案太多");
    expect(screen.getByLabelText("專案 id")).toHaveValue("demo-app");
    expect(screen.getByRole("button", { name: "開始匯入" })).toBeEnabled();
    expect(selectProject).not.toHaveBeenCalled();
  });

  it("goes on suggesting an id after a failed try", async () => {
    mount({ startImport: vi.fn().mockRejectedValue(new ApiRequestError(422, "找不到這個資料夾。")) });
    await userEvent.type(await screen.findByLabelText("裡面的子路徑（選填）"), "apii");
    await submit();
    expect(await screen.findByRole("alert")).toHaveTextContent("找不到這個資料夾。");
    await userEvent.type(screen.getByLabelText("裡面的子路徑（選填）"), "{Backspace}");
    expect(screen.getByLabelText("專案 id")).toHaveValue("api");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("waits through the queue and a lost connection", async () => {
    const { api, selectProject } = mount({
      importStatus: vi.fn().mockResolvedValueOnce(answer("queued")).mockRejectedValueOnce(new ApiRequestError(0, "無法連線到伺服器"))
        .mockResolvedValue(answer("done", { stats: STATS })),
    });
    await screen.findByLabelText("專案 id");
    await submit();
    expect(await screen.findByText("排隊中…")).toBeInTheDocument();
    // Locked, but focus stays in the panel so Escape and Tab go on working.
    expect(screen.getByRole("button", { name: "開始匯入" })).toHaveAttribute("aria-disabled", "true");
    expect(screen.getByRole("button", { name: "開始匯入" })).toHaveFocus();
    expect(screen.getByLabelText("專案 id")).toBeDisabled();
    await submit();
    expect(api.startImport).toHaveBeenCalledTimes(1);
    expect(await screen.findByText(/等它回來/, {}, { timeout: POLL_MS * 3 })).toBeInTheDocument();
    await waitFor(() => expect(selectProject).toHaveBeenCalledWith("demo-app"), { timeout: POLL_MS * 3 });
  });

  it("does not pull the user away when the panel was closed meanwhile", async () => {
    const { selectProject } = mount({
      importStatus: vi.fn().mockResolvedValueOnce(answer("copying")).mockResolvedValue(answer("done", { stats: STATS })),
    });
    await screen.findByLabelText("專案 id");
    await submit();
    await screen.findByText("匯入中…");
    await userEvent.click(screen.getByRole("button", { name: "關掉" }));
    const go = await screen.findByRole("button", { name: "切換過去" }, { timeout: POLL_MS * 3 });
    expect(selectProject).not.toHaveBeenCalled();
    await userEvent.click(go);
    expect(selectProject).toHaveBeenCalledWith("demo-app");
  });

  it("has nothing to offer in replay mode", () => {
    const api = stubApi({ localDirs: vi.fn() });
    renderWith(<PanelsProvider initial={{ kind: "import" }}><Host /></PanelsProvider>, ready(), { api, mode: "replay", replay: fakeReplay().handle });
    expect(screen.getByText(/回放模式沒有後端/)).toBeInTheDocument();
    expect(api.localDirs).not.toHaveBeenCalled();
  });
});
