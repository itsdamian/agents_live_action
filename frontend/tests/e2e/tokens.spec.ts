// Streamed answers in a real browser (F13), against the `tokens` replay (a real backend run with
// LIVE_TOKENS): a bubble shows the text growing while its desk works, the task finishes, no console
// errors. No backend, no network.

import { readFileSync } from "node:fs";
import { expect, test, type BrowserContext, type Locator } from "@playwright/test";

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

// The end of a bubble's text must really be on screen: only a browser lays text out, so the unit
// tests cannot see a mark that is in the DOM but clipped away.
const recorded = readFileSync(new URL("../../public/replay/tokens.jsonl", import.meta.url), "utf8")
  .trim().split("\n").map((line) => JSON.parse(line) as { t: number; event: string; data: Record<string, unknown> });
const LONG_LINE = "a long line of the answer that wraps over and over ".repeat(4) + "END";

/** Is the last character of the text inside the bubble's visible box? */
const endVisible = (text: Locator) =>
  text.evaluate((el) => {
    const texts = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    let node = texts.nextNode() as Text;
    for (let next = node; next; next = texts.nextNode() as Text) node = next;
    const range = document.createRange();
    range.setStart(node, node.length - 1);
    range.setEnd(node, node.length);
    const end = range.getBoundingClientRect();
    for (let box = el.parentElement; box && !box.hasAttribute("data-desk"); box = box.parentElement) {
      if (getComputedStyle(box).overflowY !== "hidden") continue;
      const b = box.getBoundingClientRect();
      if (end.bottom > b.bottom + 1 || end.top < b.top - 1) return false;
    }
    const own = el.getBoundingClientRect();
    return end.height > 0 && end.bottom <= own.bottom + 1;
  });

for (const width of [1280, 390, 320]) {
  for (const kind of ["interrupted", "truncated"] as const) {
    test(`tokens: the end of a long ${kind} answer is on screen at ${width}px`, async ({ page, context }) => {
      const first = recorded.findIndex((e) => e.event === "agent:token" && e.data.station === "swe");
      const start = recorded.slice(0, first);
      const t = recorded[first]!.t;
      const token = (seq: number, text: string, over = {}) =>
        ({ t: t + seq, event: "agent:token", data: { ...recorded[first]!.data, seq, text, ...over } });
      const done = recorded.find((e) => e.event === "station:update" && e.data.station === "swe" && e.data.status === "done")!;
      const rest = kind === "truncated"
        ? [token(1, LONG_LINE), token(2, "", { final: true, truncated: true })]
        : [
            token(1, "said before the failure\n\n"),
            { ...done, t: t + 2, data: { ...done.data, status: "error", success: false, error: "refusal" } }, // before the last tokens, as the backend sends it
            token(3, `${LONG_LINE}\n\n`),
            token(4, "", { final: true }),
          ];
      const body = [...start, ...rest].map((e) => JSON.stringify(e)).join("\n") + "\n";
      await context.route("**/replay/long-answer.jsonl", (r) => r.fulfill({ status: 200, contentType: "text/plain", body }));
      await page.setViewportSize({ width, height: 844 });
      await page.goto("/?replay=long-answer&speed=10");
      const text = page.locator(`[data-desk="swe"] [data-tokens="${kind === "truncated" ? "streaming" : "interrupted"}"] [data-bubble-text]`);
      await expect(text).toHaveText(kind === "truncated" ? /END…（以下省略）$/ : /END（中斷）$/);
      expect(await endVisible(text)).toBe(true);
      expect(await text.locator("span").evaluate((mark) => mark.getClientRects().length)).toBe(1); // the mark is not split
    });
  }
}

for (const width of [1280, 390, 320]) {
  test(`the note hides neither × nor the tray's numbers, and the page does not jump, at ${width}px`, async ({ page, context }) => {
    // Reduced motion: the note is placed without a flight. The recording is cut to a failing SWE.
    await page.emulateMedia({ reducedMotion: "reduce" });
    const at = recorded.findIndex((e) => e.event === "station:update" && e.data.station === "swe");
    const done = recorded.find((e) => e.event === "station:update" && e.data.station === "swe" && e.data.status === "done")!;
    const failed = { t: recorded[at]!.t + 4000, event: "task:failed", data: { task: { ...(done.data.task as object), status: "failed" }, reason: "refusal", failed_count: 1 } };
    const body = [...recorded.slice(0, at + 1), failed].map((e) => JSON.stringify(e)).join("\n") + "\n";
    await context.route("**/replay/note-spots.jsonl", (r) => r.fulfill({ status: 200, contentType: "text/plain", body }));
    await page.setViewportSize({ width, height: 844 });
    await page.goto("/?replay=note-spots");
    await expect(page.getByTestId("stat-in-flight")).toHaveText("0");
    const stageTop = () => page.locator('[data-kind="inbox"]').evaluate((el) => Math.round(el.getBoundingClientRect().top + scrollY));
    const idle = await stageTop();

    const note = page.locator('[data-task="task-002"]');
    const overlaps = (selector: string) =>
      note.evaluate((el, sel) => {
        const n = el.getBoundingClientRect();
        return [...document.querySelectorAll(sel)].filter((o) => {
          const r = o.getBoundingClientRect();
          return n.left < r.right - 1 && r.left < n.right - 1 && n.top < r.bottom - 1 && r.top < n.bottom - 1;
        }).length;
      }, selector);

    await expect(note).toHaveAttribute("data-at", "swe");
    await expect(page.getByTestId("stat-in-flight")).toHaveText("1");
    expect(await stageTop()).toBe(idle);
    await expect.poll(() => overlaps('[data-desk="swe"]')).toBe(1); // it is on its desk
    expect(await overlaps('[data-desk="swe"] button[aria-label$="離開"] > span')).toBe(0);

    await expect(note).toHaveAttribute("data-at", "outbox", { timeout: 15_000 });
    await expect.poll(() => overlaps('[data-kind="outbox"]')).toBe(1); // it is at the tray
    expect(await overlaps('[data-kind="outbox"] [data-testid="outbox-count"], [data-kind="outbox"] small')).toBe(0);
  });
}

/** Pairs of (note or its badge) and `selector` elements that overlap by more than 1 px. */
const noteOverlaps = (note: Locator, selector: string) =>
  note.evaluate((el, sel) => {
    const boxes = [el, ...el.children].map((e) => e.getBoundingClientRect());
    return [...document.querySelectorAll(sel)].filter((o) => {
      const r = o.getBoundingClientRect();
      return boxes.some((n) => n.left < r.right - 1 && r.left < n.right - 1 && n.top < r.bottom - 1 && r.top < n.bottom - 1);
    }).length;
  }, selector);

for (const width of [1280, 768, 390, 320]) {
  test(`crowded: a note waiting at 待辦 covers no bubble below it at ${width}px`, async ({ page, context }) => {
    // Cut right after the task is created, so the note stays at the tray.
    const lines = readFileSync(new URL("../../public/replay/crowded.jsonl", import.meta.url), "utf8").split("\n");
    const created = lines.findIndex((l) => l.includes('"task:created"'));
    const body = lines.slice(0, created + 1).join("\n") + "\n";
    await context.route("**/replay/crowded-inbox.jsonl", (r) => r.fulfill({ status: 200, contentType: "text/plain", body }));
    await page.emulateMedia({ reducedMotion: "reduce" });
    await page.setViewportSize({ width, height: 844 });
    await page.goto("/?replay=crowded-inbox");
    const note = page.locator('[data-task][data-at="inbox"]').first();
    await expect(note).toBeVisible({ timeout: 15_000 });
    expect(await noteOverlaps(note, "[data-desk] [data-state]:has([data-bubble-text])")).toBe(0);
  });

  test(`default-run: a finished note's rework badge covers no tray text at ${width}px`, async ({ page }) => {
    await page.emulateMedia({ reducedMotion: "reduce" });
    await page.setViewportSize({ width, height: 844 });
    await page.goto("/?replay=default-run&speed=5");
    const note = page.locator('[data-task][data-at="outbox"]:has([data-testid="rework-badge"])').first();
    await expect(note).toBeVisible({ timeout: 30_000 });
    expect(await noteOverlaps(note, '[data-kind="outbox"] [data-testid="outbox-count"], [data-kind="outbox"] small')).toBe(0);
  });
}
