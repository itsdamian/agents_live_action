// The session lines in a real browser against the real backend with Mock sessions: the five scenarios
// (specs/claude-session-lines, AC3, AC13), the decision about the changes by keyboard, and the project notes.

import { existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { expect, test, type APIRequestContext, type Locator, type Page } from "@playwright/test";

const API = "/api/projects/demo";
const inProject = (path: string) => join(process.env.SESSION_E2E_DIR!, "projects/demo", path);
test.describe.configure({ mode: "serial" });

const problems: string[] = [];
// The dev server mounts twice (see exec.spec.ts); a refused approval is a 409 the browser logs.
const EXPECTED = /WebSocket is closed before the connection is established|status of 409/;
test.beforeEach(async ({ page }) => {
  problems.length = 0;
  page.on("console", (m) => {
    if ((m.type() === "error" || m.type() === "warning") && !EXPECTED.test(m.text())) problems.push(`${m.type()}: ${m.text()}`);
  });
  page.on("pageerror", (e) => problems.push(`pageerror: ${e.message}`));
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.goto("/?project=demo");
  await expect(page.getByTestId("connection")).toHaveText("已連線");
});
test.afterEach(() => expect(problems).toEqual([]));

const lead = (page: Page) => page.locator('[data-desk$="/lead"]');
const subs = (page: Page) => page.locator("[data-sub]");
const panel = (page: Page) => page.locator("[data-changes]");
const outbox = (page: Page) => page.getByRole("button", { name: /^完成：/ }).last(); // of the session line
const says = (page: Page) => panel(page).getByRole("status");

async function send(page: Page, request: APIRequestContext, title: string): Promise<string> {
  const line = (await (await request.get(`${API}/pipelines`)).json()).pipelines.find((p: { mode?: string }) => p.mode === "session").id;
  const made = await request.post(`${API}/tasks`, { data: { title, pipeline: line } });
  expect(made.status()).toBe(201);
  return (await made.json()).task.id;
}
const waits = (page: Page) => expect(lead(page)).toHaveAttribute("data-state", "waiting");
async function press(page: Page, inside: Locator, name: string | RegExp) {
  await inside.getByRole("button", { name }).focus();
  await page.keyboard.press("Enter");
}
const detail = async (request: APIRequestContext, id: string) => (await request.get(`${API}/tasks/${id}`)).json();

test("a new line is a session line, with its settings", async ({ page }) => {
  await page.getByRole("button", { name: "生產線" }).click();
  await page.getByRole("button", { name: "新增一條線" }).click();
  await expect(page.getByRole("radio", { name: /Claude Code session/ })).toBeChecked();
  await page.getByLabel(/^名稱/).fill("AI 線");
  await page.getByRole("button", { name: "新增", exact: true }).click();
  await expect(lead(page)).toBeVisible();
  await expect(lead(page).getByRole("button", { name: /離開/ })).toHaveCount(0);
});

test("[solo]: the lead works alone; looked at, sent back with a higher limit, approved and undone by keyboard", async ({ page, request }) => {
  const id = await send(page, request, "修錯字 [solo] [many]");
  await waits(page);
  await expect(subs(page)).toHaveCount(0);
  await press(page, lead(page), "看差異");
  await press(page, panel(page), /src\/page.html/);
  await expect(panel(page).getByText("<script>document.title")).toBeVisible();
  await expect(page).not.toHaveTitle("ran");

  await press(page, panel(page), "重做");
  await page.keyboard.type("標題改成中文");
  await page.keyboard.press("Tab");
  await page.keyboard.press("ControlOrMeta+a");
  await page.keyboard.type("3");
  await page.keyboard.press("Enter");
  await expect(says(page)).toHaveText(/還在工作/);
  await expect(says(page)).toHaveText(/等你決定/);
  await expect(panel(page)).toContainText("$3.00");

  await press(page, panel(page), "可以，寫入專案");
  await expect(says(page)).toHaveText(/已經寫入專案/);
  await expect(says(page)).toBeFocused();
  expect(readFileSync(inProject("README.md"), "utf8")).toContain("search page");
  expect(existsSync(inProject("old.txt"))).toBe(false);
  const steps = (await detail(request, id)).runs[0].steps as { note: string | null }[];
  expect(steps.map((s) => s.note)).toContain("標題改成中文");

  await press(page, panel(page), "復原這些修改");
  await press(page, page.getByRole("alertdialog"), "復原");
  await expect(says(page)).toHaveText(/已復原/);
  expect(readFileSync(inProject("README.md"), "utf8")).toBe("# demo\n");
  expect(existsSync(inProject("old.txt"))).toBe(true);
});

test("[team]: a desk for each subagent; approved from the desk, the proposed note still waits", async ({ page, request }) => {
  const id = await send(page, request, "加上搜尋 [team]");
  await expect(subs(page)).toHaveCount(3);
  await expect(page.locator("[data-session-meter]")).toContainText("上限 $2.00");
  await waits(page);
  await expect(subs(page)).toHaveCount(0);
  await press(page, lead(page), "可以");
  await expect.poll(async () => (await detail(request, id)).task.status).toBe("done");
  await expect(page.locator("[data-floor] :focus")).toHaveCount(1); // not lost with the button
  await page.getByRole("button", { name: "專案筆記" }).click();
  const waiting = page.getByRole("region", { name: "等你決定的提議" });
  await expect(waiting.getByRole("listitem")).toHaveCount(1);
  await waiting.getByRole("button", { name: "存入" }).click();
  await expect(waiting).toHaveCount(0);
  const kept = page.getByRole("region", { name: "目前的筆記" });
  await press(page, kept, "修改");
  await press(page, kept, "取消");
  await page.keyboard.press("Enter"); // once more by mistake: nothing happens, above all no 刪除
  await expect(kept.getByRole("button", { name: "刪除" })).not.toBeFocused();
  await expect(kept.locator(":focus")).toHaveCount(1);
  await expect(page.getByRole("region", { name: "目前的筆記" })).toContainText("來自任務");

  await outbox(page).click();
  await page.locator(`button[data-task="${id}"]`).click();
  await page.getByRole("tab", { name: "分工" }).click();
  await expect(page.locator("[data-person]")).toHaveCount(4);
  await page.locator('[data-person="lead"] summary').click();
  await expect(page.getByRole("list", { name: "Lead執行過的指令" })).toContainText("執行專案測試");
  await expect(page.locator('[data-person="fake-3"]')).toContainText("執行過的指令（1）");
});

test("[fix]: the system's own test fails once, the session repairs it, then it is your turn", async ({ page, request }) => {
  const id = await send(page, request, "修 API [fix]");
  await waits(page);
  const found = await detail(request, id);
  expect(found.task.rework_count).toBe(1);
  expect(found.runs[0].executions.map((x: { passed: boolean }) => x.passed)).toEqual([false, true]);
  // Someone else put a file where one is to be written: nothing is written, and it stays open.
  mkdirSync(inProject("mock-demo"), { recursive: true });
  writeFileSync(inProject(`mock-demo/${id}.md`), "mine\n");
  await press(page, lead(page), "看差異");
  await press(page, panel(page), "可以，寫入專案");
  await expect(panel(page).getByRole("alert")).toContainText(`mock-demo/${id}.md`);
  await expect(panel(page).getByRole("button", { name: "可以，寫入專案" })).toBeFocused();
  await press(page, panel(page), "重做");
  await page.keyboard.press("Escape");
  await expect(page.locator("[data-changes]:focus, [data-changes] :focus")).toHaveCount(1);
  expect(readFileSync(inProject(`mock-demo/${id}.md`), "utf8")).toBe("mine\n");
  await press(page, panel(page), "放棄");
  await press(page, page.getByRole("alertdialog"), "放棄");
  await expect(says(page)).toHaveText(/沒有寫入專案/);
});

for (const [scenario, reason] of [["cap", /費用達到上限/], ["error", /./]] as const) {
  test(`[${scenario}]: the task fails and says why`, async ({ page, request }) => {
    const id = await send(page, request, `大改版 [${scenario}]`);
    await expect.poll(async () => (await detail(request, id)).task.status).toBe("failed");
    const why = (await detail(request, id)).runs[0].reason as string;
    expect(why).toMatch(reason);
    await outbox(page).click();
    await page.locator(`button[data-task="${id}"]`).click();
    await page.getByRole("tab", { name: "執行紀錄" }).click();
    await expect(page.getByRole("tabpanel")).toContainText(why);
  });
}

test("中止 ends a session at work", async ({ page, request }) => {
  const id = await send(page, request, "停下來 [team]");
  await expect(subs(page).first()).toBeVisible();
  await page.reload(); // the task is still known to be at work
  await expect(page.getByTestId("stat-in-flight")).toContainText("1");
  await page.getByRole("button", { name: "中止" }).click();
  await page.evaluate(() => {
    const w = window as unknown as { through: string[] };
    w.through = [];
    document.getElementById("root")!.addEventListener("click", (e) => { if (!(e.target as Element).closest('[role="alertdialog"]')) w.through.push((e.target as Element).outerHTML.slice(0, 80)); });
  });
  await page.getByRole("alertdialog").getByRole("button", { name: "中止" }).dblclick();
  expect(await page.evaluate(() => (window as unknown as { through: string[] }).through)).toEqual([]); // nothing under the dialog
  await expect.poll(async () => (await detail(request, id)).task.status).toBe("failed");
  await expect(subs(page)).toHaveCount(0);
  await expect(page.locator("[data-session-meter]")).toHaveCount(0);
});
