// Lines in the HUD (F16b), in a real browser against a replay (no backend, no network): add a line
// from the "生產線" panel, see its floor, take a seat off that floor, delete the line again.

import { expect, test, type BrowserContext, type Page } from "@playwright/test";

const DESKTOP = { width: 1280, height: 800 };

// Same harness as smoke.spec.ts: nothing leaves the browser, /api and /ws answer 503.
async function offline(context: BrowserContext) {
  await context.routeWebSocket(/.*/, (ws) => void ws.close({ code: 1008, reason: "e2e: no backend" }));
  await context.route(
    (url) => url.hostname !== "localhost" && url.hostname !== "127.0.0.1",
    (route) =>
      new URL(route.request().url()).hostname === "fonts.googleapis.com"
        ? route.fulfill({ status: 200, contentType: "text/css", body: "" })
        : route.abort("blockedbyclient"),
  );
  await context.route(
    (url) => (url.hostname === "localhost" || url.hostname === "127.0.0.1") && /^\/(api|ws)(\/|$)/.test(url.pathname),
    (route) => route.fulfill({ status: 503, contentType: "application/json", body: JSON.stringify({ detail: "e2e: no backend" }) }),
  );
}

test.beforeEach(async ({ context }) => {
  await offline(context);
});

async function open(page: Page) {
  await page.setViewportSize(DESKTOP);
  await page.goto("/?replay=default-run");
  await page.locator("[data-desk]").first().waitFor();
}

test("add a fast line, take a seat off its floor, delete it again", async ({ page }) => {
  const errors: string[] = [];
  page.on("console", (m) => {
    if (m.type() === "error" || m.type() === "warning") errors.push(m.text());
  });
  await open(page);
  await expect(page.locator("[data-floor]")).toHaveCount(1);

  // Add 快線 with PM and SWE, taking critical tasks.
  await page.getByRole("button", { name: "生產線", exact: true }).click();
  await page.getByRole("button", { name: "新增一條線" }).click();
  await page.getByLabel(/^名稱/).fill("快線");
  await page.getByLabel(/^id/).fill("fast");
  await page.getByRole("button", { name: "加到最後" }).click(); // PM (first free)
  await page.getByRole("button", { name: "加到最後" }).click(); // then SWE
  await page.getByRole("checkbox", { name: "緊急" }).click();
  await page.getByRole("button", { name: "新增", exact: true }).click();
  const fast = page.locator('[data-line="fast"]');
  await expect(fast).toContainText("收：優先序是 緊急的任務。");

  // A second floor with its two desks.
  const floor = page.locator('[data-floor="fast"]');
  await expect(page.locator("[data-floor]")).toHaveCount(2);
  await expect(floor.getByRole("heading", { name: "快線" })).toBeVisible();
  await expect(floor.locator("[data-desk]")).toHaveCount(2);

  // The task form now offers the line, and previews it from the priority.
  await page.getByRole("button", { name: "派一張任務" }).click();
  await page.getByLabel("優先序").selectOption({ label: "緊急" });
  await expect(page.getByText("依目前的標題與優先序，會走「快線」。")).toBeVisible();
  await page.keyboard.press("Escape");

  // Take SWE off the fast floor only: main keeps its three desks.
  const mainDesks = await page.locator('[data-floor="main"] [data-desk]').count();
  await floor.getByRole("button", { name: /^請 .* 離開$/ }).nth(1).click();
  await expect(floor.locator("[data-desk]")).toHaveCount(1);
  await expect(page.locator('[data-floor="main"] [data-desk]')).toHaveCount(mainDesks);

  // Delete the line: back to one floor.
  await page.getByRole("button", { name: "生產線", exact: true }).click();
  await page.getByRole("button", { name: "刪除 快線" }).click();
  await page.getByRole("alertdialog").getByRole("button", { name: "刪除" }).click();
  await expect(page.locator("[data-floor]")).toHaveCount(1);
  await expect(page.locator('[data-line="fast"]')).toHaveCount(0);

  expect(errors).toEqual([]);
});

test("recorded-parallel (real backend): a note flies on each floor at the same time, both land, clean console", async ({ page }) => {
  const problems: string[] = [];
  page.on("console", (m) => {
    if (m.type() === "error" || m.type() === "warning") problems.push(`${m.type()}: ${m.text()}`);
  });
  page.on("pageerror", (e) => problems.push(`pageerror: ${e.message}`));
  await page.setViewportSize(DESKTOP);
  await page.goto("/?replay=recorded-parallel&speed=2"); // 16 s recorded → about 8 s
  await page.locator("[data-desk]").first().waitFor();
  await expect(page.locator("[data-floor]")).toHaveCount(2);

  // While both lines work, 快線's note sits at one of its desks and 主線's at one of its own.
  const fastNote = page.locator('[data-task="task-012"]');
  const mainNote = page.locator('[data-task="task-013"]');
  await expect
    .poll(async () => {
      const [fast, main] = [await fastNote.getAttribute("data-at"), await mainNote.getAttribute("data-at")];
      return Boolean(fast?.startsWith("fast/") && main && !main.includes("/") && main !== "inbox" && main !== "outbox");
    }, { timeout: 10_000 })
    .toBe(true);
  // The same agent works on both floors at once.
  await expect(page.locator('[data-floor="fast"] [data-desk="fast/swe"][data-state="working"]')).toBeVisible({ timeout: 10_000 });
  await expect(page.locator('[data-floor="main"] [data-desk="swe"][data-state="working"]')).toBeVisible();

  // Both land in their own floor's outbox; nothing is left working.
  await expect(fastNote).toHaveAttribute("data-at", "outbox", { timeout: 20_000 });
  await expect(mainNote).toHaveAttribute("data-at", "outbox", { timeout: 30_000 });
  await expect(page.getByTestId("stat-in-flight")).toHaveText("0");
  expect(problems).toEqual([]);
});
