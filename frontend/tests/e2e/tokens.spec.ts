// Streamed answers in a real browser (F13), against the `tokens` replay (a real backend run with
// LIVE_TOKENS): a bubble shows the text growing while its desk works, the task finishes, no console
// errors. No backend, no network.

import { expect, test, type BrowserContext } from "@playwright/test";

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

test("tokens: a working desk's bubble streams its answer, the task finishes, clean console", async ({ page }) => {
  const problems: string[] = [];
  page.on("console", (m) => {
    if (m.type() === "error" || m.type() === "warning") problems.push(`${m.type()}: ${m.text()}`);
  });
  page.on("pageerror", (e) => problems.push(`pageerror: ${e.message}`));
  await page.setViewportSize({ width: 1280, height: 800 });
  await page.goto("/?replay=tokens&speed=2"); // 20 s recorded -> about 10 s
  await page.locator("[data-desk]").first().waitFor();

  // QA's answer is the longest: catch its bubble streaming and the text growing.
  const qa = page.locator('[data-desk="qa"] [data-tokens="streaming"] [data-bubble-text]');
  await expect(qa).toBeVisible({ timeout: 20_000 });
  const first = (await qa.textContent()) ?? "";
  await expect.poll(async () => ((await qa.textContent()) ?? "") !== first, { timeout: 5_000 }).toBe(true);

  // The run finishes; every desk is back to its phase text (no streaming bubble left).
  await expect(page.locator('[data-task="task-002"]')).toHaveAttribute("data-at", "outbox", { timeout: 20_000 });
  await expect(page.locator("[data-tokens]")).toHaveCount(0, { timeout: 5_000 });
  expect(problems).toEqual([]);
});
