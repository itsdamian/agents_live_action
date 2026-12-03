// AC11 for the execution station, in a real browser: enable it in 執行環境, seat a run agent,
// dispatch a task, watch the commands go by, see the first pass fail and be reworked, then read the
// execution report in the task detail. Backend: RUNNER_MODE=fake + Mock LLM (see the config).

import { expect, test, type Page } from "@playwright/test";

const TITLE = "加上問候函式";

test.describe.configure({ mode: "serial" });

const problems: string[] = [];
// This suite runs on the Vite dev server, where React StrictMode mounts the page twice and closes the
// first WebSocket while it is still connecting; the browser logs that as a warning. The production
// build (tests/e2e, tests/live) never does, so only this exact message is let through.
const DEV_ONLY = /WebSocket is closed before the connection is established/;
test.beforeEach(async ({ page }) => {
  page.on("console", (m) => {
    if ((m.type() === "error" || m.type() === "warning") && !DEV_ONLY.test(m.text())) problems.push(`${m.type()}: ${m.text()}`);
  });
  page.on("pageerror", (e) => problems.push(`pageerror: ${e.message}`));
});

const desk = (page: Page, name: string) => page.getByRole("group", { name: new RegExp(`^${name}：`) });
const stat = async (page: Page, id: string) => Number(await page.getByTestId(`stat-${id}`).textContent());

async function open(page: Page) {
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.goto("/?project=demo");
  await expect(page.getByTestId("connection")).toHaveText("已連線");
  await page.locator("[data-desk]").first().waitFor();
}

test("the backend is the fake runner and nothing is switched on yet", async ({ page, request }) => {
  const health = await (await request.get("/api/health")).json();
  expect(health.runner).toEqual({ mode: "fake", ok: true });
  await open(page);
  await page.getByRole("button", { name: "新增 agent" }).click();
  const run = page.getByRole("radio", { name: /^執行/ });
  await expect(run).toBeDisabled();
  await expect(page.getByText(/還沒啟用執行站/)).toBeVisible();
});

test("執行環境: pick the Go template, switch it on, save", async ({ page }) => {
  await open(page);
  await page.getByRole("button", { name: "執行環境" }).click();
  const form = page.getByRole("form", { name: "執行環境" });
  await expect(form.getByTestId("runner-status")).toContainText("假 runner");
  await form.getByLabel("範本").selectOption("go");
  await expect(form.getByLabel(/^第 1 個指令$/)).toHaveValue("gofmt -l .");
  await expect(form.getByLabel(/^第 4 個指令$/)).toHaveValue("go test ./...");
  await form.getByLabel(/^啟用執行站/).check();
  await form.getByRole("button", { name: "儲存" }).click();
  await expect(form.getByText("已儲存，立即生效。")).toBeVisible();
});

test("add a run seat behind SWE: visor, 沙盒 badge, no prompt or model fields", async ({ page }) => {
  await open(page);
  const before = await page.locator("[data-desk]").count();
  await page.getByRole("button", { name: "新增 agent" }).click();
  await page.getByLabel(/^名字/).fill("執行");
  await page.getByLabel(/^負責什麼/).fill("在沙盒跑建置與測試");
  const run = page.getByRole("radio", { name: /^執行/ });
  await expect(run).toBeEnabled();
  await run.check();
  await expect(page.getByLabel(/^給他的指示/)).toHaveCount(0);
  await expect(page.getByRole("form", { name: "新同事報到" }).getByLabel("模型", { exact: true })).toHaveCount(0);
  await expect(page.getByLabel("造型")).toHaveValue("visor");
  await page.getByLabel("座位").selectOption({ label: "坐在 SWE 後面" });
  await page.getByRole("button", { name: "請他上工" }).click();
  await expect(desk(page, "執行")).toBeVisible();
  await expect(page.locator("[data-desk]")).toHaveCount(before + 1);
  await expect(desk(page, "執行").locator("[data-model]")).toHaveText("沙盒");
  await expect(desk(page, "執行").locator("svg[data-look='visor']")).toBeVisible();
});

test("dispatch: per-command progress, one failed pass reworked, then done", async ({ page }) => {
  await open(page);
  await page.getByRole("button", { name: "派一張任務", exact: true }).click();
  await page.getByLabel("標題").fill(TITLE);
  await page.getByRole("radio", { name: "不用" }).check();
  await page.getByRole("button", { name: "派出任務" }).click();
  await expect(page.getByText(`任務「${TITLE}」已派出。`)).toBeVisible();

  // The commands go by one at a time (each waits MOCK_STEP_DELAY_MS), with the status line saying so.
  const runner = desk(page, "執行");
  await expect(runner).toContainText("執行 `go build ./...`（2/4）");
  await expect(runner).toContainText("沙盒執行中");
  await expect(runner).toContainText("執行 `go test ./...`（4/4）");

  // The first pass fails: SWE is sent back, the second pass passes, QA finishes.
  await expect.poll(() => stat(page, "reworks")).toBeGreaterThanOrEqual(1);
  await expect.poll(() => stat(page, "completed"), { timeout: 60_000 }).toBe(1);
  await expect(page.getByTestId("stat-reworks")).toHaveText("1");
  await expect(page.locator('[data-desk][data-state="idle"]')).toHaveCount(4, { timeout: 10_000 });
});

test("task detail 執行報告: two passes (failed, then passed), the full report link works", async ({ page, request }) => {
  await open(page);
  // The note wall opens from the outbox tray; the card carries the 執行 tag.
  await page.getByRole("button", { name: /^完成：/ }).click();
  const card = page.locator("[data-task]", { hasText: TITLE }).first();
  await expect(card.locator("[data-passed]")).toHaveAttribute("data-passed", "true");
  await card.click();
  await page.getByRole("tab", { name: "執行報告" }).click();
  const panel = page.getByRole("tabpanel");
  const first = panel.getByRole("region", { name: "執行 第 1 次執行" });
  const second = panel.getByRole("region", { name: "執行 第 2 次執行" });
  await expect(first).toContainText("沒通過");
  await expect(second).toContainText("通過");
  await expect(second.getByRole("row")).toHaveCount(5); // header + 4 commands
  await expect(first.locator('tr[data-verdict="fail"]').first()).toBeVisible();
  const href = await first.getByRole("link", { name: "完整報告" }).getAttribute("href");
  expect(href).toMatch(/deliverables\/.*_report\.md$/);
  const report = await request.get(href!);
  expect(report.status()).toBe(200);
  expect(await report.text()).toContain("go build");
});

test("a reload still shows the execution report (it comes from the server)", async ({ page }) => {
  await open(page);
  await page.getByRole("button", { name: /^完成：/ }).click();
  await page.locator("[data-task]", { hasText: TITLE }).first().click();
  await page.getByRole("tab", { name: "執行報告" }).click();
  await expect(page.getByRole("tabpanel").getByRole("region", { name: /第 \d 次執行/ })).toHaveCount(2);
});

test("no console errors or warnings in any of the above", () => {
  expect(problems).toEqual([]);
});
