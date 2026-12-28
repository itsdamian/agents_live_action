import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { vi } from "vitest";
import { ApiRequestError } from "../../net/api";
import type { ExecutionTemplate } from "../../types/api";
import { ready } from "../../test/factories";
import { executionOverview, renderWith, stubApi } from "../../test/render";
import { argvText, ExecutionPanel, parseArgv, runnerText, sameSettings } from "./ExecutionPanel";

const cmd = (argv: string[], over = {}) => ({ argv, required: true, timeout_s: 120, fail_on_output: false, ...over });
const GO: ExecutionTemplate = {
  name: "go", enabled: false, template: "go", image: "golang:1.27-bookworm@sha256:abc", env: { GOPROXY: "off" },
  commands: [cmd(["gofmt", "-l", "."], { fail_on_output: true, timeout_s: 60 }), cmd(["go", "build", "./..."]), cmd(["go", "test", "./..."], { timeout_s: 180 })],
  total_timeout_s: 300, exclude: [], suggest_allow: ["go", "gofmt"], max_suggested: 3,
};
const JAVA: ExecutionTemplate = {
  name: "java", enabled: false, template: "java", image: "ala-sandbox-java:21-1", env: { HOME: "/tmp" },
  commands: [cmd(["mvn", "-o", "-q", "-B", "compile"], { timeout_s: 180 }), cmd(["mvn", "-o", "-q", "-B", "test"], { timeout_s: 300 })],
  total_timeout_s: 600, exclude: ["target"], suggest_allow: ["java", "javac"], max_suggested: 3,
};

function mount(over: Parameters<typeof executionOverview>[0] = {}, extra: Record<string, unknown> = {}) {
  const api = stubApi({
    execution: vi.fn().mockResolvedValue(executionOverview({ enabled: false, mode: "fake", ...over })),
    executionTemplates: vi.fn().mockResolvedValue({ templates: [GO, JAVA] }),
    ...extra,
  });
  renderWith(<ExecutionPanel />, ready(), { api, projectId: "demo" });
  return api;
}
const label = (t: string | RegExp) => screen.getByLabelText(t);
const save = () => userEvent.click(screen.getByRole("button", { name: "儲存" }));
const commandInputs = () => screen.getAllByLabelText(/^第 \d+ 個指令$/) as HTMLInputElement[];
const last = (api: ReturnType<typeof stubApi>) => (api.putExecution as ReturnType<typeof vi.fn>).mock.calls.at(-1)![1];
const ok = (effective: "now" | "next_task", over = {}) => ({ ...executionOverview({ enabled: true, mode: "fake", ...over }), effective });

describe("quotes in a command", () => {
  it("an argument with spaces is written in quotes and sent as one argument", async () => {
    const saved = { ...executionOverview({ enabled: true, mode: "fake" }) };
    const api = mount({ enabled: false, mode: "fake" }, { putExecution: vi.fn().mockResolvedValue({ ...saved, effective: "now" }) });
    await screen.findByTestId("runner-status");
    await userEvent.selectOptions(label("範本"), "go");
    await userEvent.click(screen.getByRole("button", { name: "新增指令" }));
    const box = commandInputs()[3]!;
    await userEvent.click(box);
    await userEvent.paste('go -C core test -run "Test One|Test Two" ./...');
    await userEvent.click(label(/^啟用執行站/));
    await save();
    expect(last(api).commands[3].argv).toEqual(["go", "-C", "core", "test", "-run", "Test One|Test Two", "./..."]);
  });

  it("an unterminated quote is named next to that command and nothing is sent", async () => {
    const api = mount({ enabled: false, mode: "fake" });
    await screen.findByTestId("runner-status");
    await userEvent.selectOptions(label("範本"), "go");
    await userEvent.click(label(/^啟用執行站/));
    await userEvent.click(commandInputs()[1]!);
    await userEvent.paste(' -run "oops');
    expect(commandInputs()[1]).toHaveAttribute("aria-invalid", "true");
    expect(commandInputs()[1]).toHaveAccessibleDescription(/引號.*沒有結束/);
    await save();
    expect(screen.getByRole("alert")).toHaveTextContent("第 2 個指令：引號（\"）沒有結束");
    expect(api.putExecution).not.toHaveBeenCalled();
  });

  it("the hint says what is supported", async () => {
    mount();
    await screen.findByTestId("runner-status");
    expect(screen.getByText(/參數裡有空白時用引號包起來/)).toBeInTheDocument();
    expect(screen.getByText(/不會經過 shell/)).toBeInTheDocument();
  });

  it("template commands load and show exactly as before (no stray quotes)", async () => {
    mount({ enabled: false, mode: "fake" });
    await screen.findByTestId("runner-status");
    await userEvent.selectOptions(label("範本"), "go");
    expect(commandInputs().map((i) => i.value)).toEqual(["gofmt -l .", "go build ./...", "go test ./..."]);
  });
});

describe("尚未儲存的提示", () => {
  it("sameSettings ignores key order but sees a changed command", () => {
    const a = { ...GO } as never;
    const reordered = JSON.parse(JSON.stringify({ commands: GO.commands, image: GO.image, enabled: GO.enabled, template: GO.template, env: GO.env, total_timeout_s: GO.total_timeout_s, exclude: GO.exclude, suggest_allow: GO.suggest_allow, max_suggested: GO.max_suggested }));
    const { name: _n, ...plain } = a as { name: string };
    expect(sameSettings(plain as never, reordered)).toBe(true);
    expect(sameSettings(plain as never, { ...reordered, commands: [...reordered.commands.slice(1)] })).toBe(false);
  });

  it("appears when the form differs from what the server holds, and goes away after a save", async () => {
    const api = mount({ enabled: false, mode: "fake" }, { putExecution: vi.fn().mockResolvedValue(ok("now")) });
    await screen.findByTestId("runner-status");
    expect(screen.queryByTestId("unsaved")).toBeNull(); // nothing edited yet
    await userEvent.selectOptions(label("範本"), "go");
    expect(screen.getByTestId("unsaved")).toHaveTextContent("有尚未儲存的變更");
    await userEvent.click(label(/^啟用執行站/));
    await save();
    expect(await screen.findByText("已儲存，立即生效。")).toBeInTheDocument();
    expect(screen.queryByTestId("unsaved")).toBeNull();
    expect(api.putExecution).toHaveBeenCalled();
  });

  it("goes away again when an edit is undone", async () => {
    mount({ enabled: false, mode: "fake" });
    await screen.findByTestId("runner-status");
    await userEvent.click(label(/^啟用執行站/));
    expect(screen.getByTestId("unsaved")).toBeInTheDocument();
    await userEvent.click(label(/^啟用執行站/));
    expect(screen.queryByTestId("unsaved")).toBeNull();
  });

  it("a command added and then deleted leaves nothing to save", async () => {
    mount({ enabled: false, mode: "fake" });
    await screen.findByTestId("runner-status");
    await userEvent.click(screen.getByRole("button", { name: "新增指令" }));
    expect(screen.getByTestId("unsaved")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "刪除第 1 個指令" }));
    expect(screen.queryByTestId("unsaved")).toBeNull();
  });
});

describe("helpers", () => {
  it("argv <-> one line", () => {
    expect(argvText(["go", "build", "./..."])).toBe("go build ./...");
    expect(parseArgv("  go   test  ./... ")).toEqual(["go", "test", "./..."]);
    expect(parseArgv("   ")).toEqual([]);
    expect(parseArgv('go test -run "Test One"')).toEqual(["go", "test", "-run", "Test One"]);
    expect(argvText(["go", "test", "-run", "Test One"])).toBe('go test -run "Test One"');
  });
  it("runner texts", () => {
    expect(runnerText({ mode: "off", ok: false }).text).toContain("RUNNER_MODE=off");
    expect(runnerText({ mode: "fake", ok: true }).text).toContain("假 runner");
    expect(runnerText({ mode: "remote", ok: true }).tone).toBe("ok");
    expect(runnerText({ mode: "remote", ok: false }).tone).toBe("bad");
  });
});

describe("ExecutionPanel", () => {
  it("loads the settings and says what the runner is", async () => {
    const api = mount({ enabled: true, mode: "remote", ok: true });
    expect(await screen.findByTestId("runner-status")).toHaveTextContent("runner 正常");
    expect(api.execution).toHaveBeenCalledWith("demo");
    expect(label(/^啟用執行站/)).toBeChecked();
  });

  it("runner off: explains it and does not let the switch be turned on", async () => {
    mount({ enabled: false, mode: "off" });
    expect(await screen.findByTestId("runner-status")).toHaveTextContent(/RUNNER_MODE=off.*compose\.runner\.yml/);
    expect(label(/^啟用執行站/)).toBeDisabled();
    expect(screen.getByText(/現在不能打開這個開關/)).toBeInTheDocument();
  });

  it("choosing a template brings its image, commands, timeouts and fixed values; the switch stays", async () => {
    mount({ enabled: true, mode: "fake" });
    await screen.findByTestId("runner-status");
    await userEvent.selectOptions(label("範本"), "go");
    expect(commandInputs().map((i) => i.value)).toEqual(["gofmt -l .", "go build ./...", "go test ./..."]);
    expect(label("範本")).toHaveValue("go");
    expect(label(/^映像檔/)).toHaveValue(GO.image);
    expect(label("第 3 個指令的逾時秒數")).toHaveValue(180);
    expect(label(/^啟用執行站/)).toBeChecked();
    expect(screen.getByRole("region", { name: "上限（唯讀）" })).toHaveTextContent("GOPROXY=off");
    await userEvent.selectOptions(label("範本"), "java");
    expect(commandInputs().map((i) => i.value)).toEqual(["mvn -o -q -B compile", "mvn -o -q -B test"]);
    expect(label(/^映像檔/)).toHaveValue("ala-sandbox-java:21-1");
    expect(label(/^全部指令的總逾時/)).toHaveValue(600);
  });

  it("the image menu lists only the allowlist (and flags one that fell off it)", async () => {
    mount({ enabled: false, mode: "fake" });
    await screen.findByTestId("runner-status");
    const options = within(label(/^映像檔/)).getAllByRole("option").map((o) => o.textContent);
    expect(options).toEqual(["（未選）", "golang:1.27-bookworm@sha256:abc", "ala-sandbox-java:21-1"]);
  });

  it("shows the fixed limits read-only", async () => {
    mount();
    const limits = await screen.findByRole("region", { name: "上限（唯讀）" });
    expect(limits).toHaveTextContent("指令最多 10 個");
    expect(limits).toHaveTextContent("單一指令逾時最多 600 秒；總逾時最多 1200 秒");
    expect(limits).toHaveTextContent("沒有網路");
    expect(within(limits).queryByRole("textbox")).toBeNull();
  });

  it("edits commands: add, change, mark optional, delete, then saves the whole object", async () => {
    const api = mount({ enabled: false, mode: "fake" }, { putExecution: vi.fn().mockResolvedValue(ok("now")) });
    await screen.findByTestId("runner-status");
    await userEvent.selectOptions(label("範本"), "go");
    await userEvent.click(label(/^啟用執行站/));
    await userEvent.click(screen.getByRole("button", { name: "刪除第 1 個指令" }));
    await userEvent.click(screen.getByRole("button", { name: "新增指令" }));
    await userEvent.type(commandInputs()[2]!, "go vet ./...");
    await userEvent.click(screen.getAllByRole("checkbox", { name: "必要" })[2]!);
    await save();
    expect(api.putExecution).toHaveBeenCalledWith("demo", expect.objectContaining({
      enabled: true, template: "go", image: GO.image, total_timeout_s: 300, suggest_allow: ["go", "gofmt"],
    }));
    expect(Object.keys(last(api)).sort()).toEqual(
      ["commands", "enabled", "env", "exclude", "image", "max_suggested", "suggest_allow", "template", "total_timeout_s"],
    ); // exactly the server's fields: no template `name`
    expect(last(api).commands).toEqual([
      cmd(["go", "build", "./..."]),
      cmd(["go", "test", "./..."], { timeout_s: 180 }),
      cmd(["go", "vet", "./..."], { required: false }),
    ]);
    expect(await screen.findByText("已儲存，立即生效。")).toBeInTheDocument();
  });

  it("202: says the change applies after the task in flight", async () => {
    mount({ enabled: true, mode: "fake" }, { putExecution: vi.fn().mockResolvedValue(ok("next_task")) });
    await screen.findByTestId("runner-status");
    await userEvent.selectOptions(label("範本"), "go");
    await save();
    expect(await screen.findByTestId("effective-next-task")).toHaveTextContent("目前這張任務結束後生效");
  });

  it("422: shows the server's message and the fields at fault, and keeps what was typed", async () => {
    const err = new ApiRequestError(422, "執行環境設定不合格", [{ field: "commands.0.timeout_s", message: "timeout_s 必須在 1 到 600 秒之間" }]);
    mount({ enabled: false, mode: "fake" }, { putExecution: vi.fn().mockRejectedValue(err) });
    await screen.findByTestId("runner-status");
    await userEvent.selectOptions(label("範本"), "go");
    await userEvent.clear(label("第 2 個指令的逾時秒數"));
    await userEvent.type(label("第 2 個指令的逾時秒數"), "9999");
    await save();
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("執行環境設定不合格");
    expect(alert).toHaveTextContent("commands.0.timeout_s：timeout_s 必須在 1 到 600 秒之間");
    expect(label("第 2 個指令的逾時秒數")).toHaveValue(9999);
  });

  it("409: shows why writing is not possible", async () => {
    const err = new ApiRequestError(409, "runner 沒有啟用（RUNNER_MODE=off），無法啟用執行站；請用 compose.runner.yml 啟動");
    mount({ enabled: true, mode: "fake" }, { putExecution: vi.fn().mockRejectedValue(err) });
    await screen.findByTestId("runner-status");
    await userEvent.selectOptions(label("範本"), "go");
    await save();
    expect(await screen.findByRole("alert")).toHaveTextContent("無法啟用執行站");
  });

  it("checks the obvious mistakes before calling the server", async () => {
    const api = mount({ enabled: true, mode: "fake" });
    await screen.findByTestId("runner-status");
    await save();
    expect(screen.getByRole("alert")).toHaveTextContent("啟用時要選一個映像檔");
    expect(screen.getByRole("alert")).toHaveTextContent("至少要有一個「必要」的指令");
    await userEvent.click(screen.getByRole("button", { name: "新增指令" }));
    await save();
    expect(screen.getByRole("alert")).toHaveTextContent("每個指令都要寫內容");
    expect(api.putExecution).not.toHaveBeenCalled();
  });

  it("replay has no backend", () => {
    const api = stubApi();
    renderWith(<ExecutionPanel />, ready(), { api, mode: "replay" });
    expect(screen.getByText(/回放模式沒有後端/)).toBeInTheDocument();
    expect(api.execution).not.toHaveBeenCalled();
  });

  it("a failed load says so", async () => {
    mount({}, { execution: vi.fn().mockRejectedValue(new ApiRequestError(404, "找不到專案")) });
    expect(await screen.findByRole("alert")).toHaveTextContent("找不到專案");
  });
});

describe("設定對象: the project default or one run agent (plan 10.2a E-c4)", () => {
  const RUN_AGENTS = [
    { id: "go-run", display_name: "Go 執行", follows_default: true },
    { id: "java-run", display_name: "Java 執行", follows_default: false },
  ];
  const projectSettings = executionOverview({ enabled: true, mode: "fake" }).settings;
  const { name: _n, enabled: _e, ...javaSettings } = JAVA;
  const view = (id: string, own: typeof javaSettings | null) => ({
    agent_id: id, follows_default: own === null, settings: own,
    effective_settings: own === null ? projectSettings : { ...own, enabled: true },
  });
  const target = () => screen.getByLabelText("設定對象") as HTMLSelectElement;

  function mountAgents(extra: Record<string, unknown> = {}) {
    const agentExecution = vi.fn((_p: string, id: string) => Promise.resolve(id === "java-run" ? view("java-run", javaSettings) : view(id, null)));
    return mount({ enabled: true, mode: "fake", runAgents: RUN_AGENTS }, { agentExecution, ...extra });
  }

  it("no run agents: no target menu, the form is the project's as before", async () => {
    mount({ enabled: true, mode: "fake" });
    await screen.findByTestId("runner-status");
    expect(screen.queryByLabelText("設定對象")).not.toBeInTheDocument();
    expect(label(/^啟用執行站/)).toBeInTheDocument();
  });

  it("lists the project default and each run agent with 跟預設 / 自訂", async () => {
    mountAgents();
    await screen.findByLabelText("設定對象");
    expect(Array.from(target().options).map((o) => o.text)).toEqual(["專案預設（總開關與預設值）", "Go 執行（跟預設）", "Java 執行（自訂）"]);
    expect(target().value).toBe("");
  });

  it("an agent that follows the default shows the project's settings, no switch, no reset button", async () => {
    const api = mountAgents();
    await userEvent.selectOptions(await screen.findByLabelText("設定對象"), "go-run");
    expect(await screen.findByTestId("agent-follows")).toHaveTextContent("「Go 執行」目前跟專案預設");
    expect(api.agentExecution).toHaveBeenCalledWith("demo", "go-run");
    expect(screen.queryByLabelText(/^啟用執行站/)).not.toBeInTheDocument();
    expect(screen.getByText(/總開關在「專案預設」；專案的執行站目前開著/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "回到跟專案預設" })).not.toBeInTheDocument();
    expect((label("範本") as HTMLSelectElement).value).toBe("go");
  });

  it("saving an agent's settings PUTs them without the switch and turns it into 自訂", async () => {
    const putAgentExecution = vi.fn().mockResolvedValue({ ...view("go-run", { ...javaSettings }), effective: "next_task" });
    const api = mountAgents({ putAgentExecution });
    await userEvent.selectOptions(await screen.findByLabelText("設定對象"), "go-run");
    await screen.findByTestId("agent-follows");
    await userEvent.selectOptions(label("範本"), "java");
    expect(screen.getByTestId("unsaved")).toBeInTheDocument();
    await save();
    const [p, id, body] = putAgentExecution.mock.calls.at(-1)!;
    expect([p, id]).toEqual(["demo", "go-run"]);
    expect(body).not.toHaveProperty("enabled");
    expect(body).toMatchObject({ template: "java", image: "ala-sandbox-java:21-1" });
    expect(api.putExecution).not.toHaveBeenCalled();
    expect(await screen.findByTestId("effective-next-task")).toHaveTextContent("已儲存，目前這張任務結束後生效。");
    expect(screen.getByTestId("agent-follows")).toHaveTextContent("「Go 執行」用自己的設定");
    expect(Array.from(target().options).map((o) => o.text)).toContain("Go 執行（自訂）");
  });

  it("an agent's own settings need an image and a required command even though it has no switch", async () => {
    const api = mountAgents();
    await userEvent.selectOptions(await screen.findByLabelText("設定對象"), "go-run");
    await screen.findByTestId("agent-follows");
    await userEvent.selectOptions(label(/^映像檔/), "");
    await save();
    expect(screen.getByRole("alert")).toHaveTextContent("要選一個映像檔。");
    expect(screen.getByRole("alert")).toHaveTextContent("至少要有一個「必要」的指令。");
    expect(api.putAgentExecution).not.toHaveBeenCalled();
  });

  it("回到跟專案預設 PUTs null and shows the project's settings again", async () => {
    const putAgentExecution = vi.fn().mockResolvedValue({ ...view("java-run", null), effective: "now" });
    mountAgents({ putAgentExecution });
    await userEvent.selectOptions(await screen.findByLabelText("設定對象"), "java-run");
    expect(await screen.findByTestId("agent-follows")).toHaveTextContent("「Java 執行」用自己的設定");
    expect((label("範本") as HTMLSelectElement).value).toBe("java");
    await userEvent.click(screen.getByRole("button", { name: "回到跟專案預設" }));
    expect(putAgentExecution).toHaveBeenCalledWith("demo", "java-run", null);
    expect(await screen.findByText("已回到跟專案預設，立即生效。")).toBeInTheDocument();
    expect(screen.getByTestId("agent-follows")).toHaveTextContent("目前跟專案預設");
    expect((label("範本") as HTMLSelectElement).value).toBe("go");
    expect(Array.from(target().options).map((o) => o.text)).toContain("Java 執行（跟預設）");
  });

  it("back to 專案預設 restores the project's form and switch; a 422 from an agent PUT lists the fields", async () => {
    const putAgentExecution = vi.fn().mockRejectedValue(new ApiRequestError(422, "執行設定的內容不合格", [{ field: "image", message: "不在允許清單" }]));
    mountAgents({ putAgentExecution });
    await userEvent.selectOptions(await screen.findByLabelText("設定對象"), "java-run");
    await screen.findByTestId("agent-follows");
    await save();
    const alert = await screen.findByRole("alert");
    expect(within(alert).getByText("image：不在允許清單")).toBeInTheDocument();
    await userEvent.selectOptions(target(), "");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(label(/^啟用執行站/)).toBeChecked();
    expect((label("範本") as HTMLSelectElement).value).toBe("go");
  });
});
