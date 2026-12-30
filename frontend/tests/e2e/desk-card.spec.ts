// The recent-actions card hangs below its desk, over whatever is there: the next line's desks and
// bubbles, or the panels under the stage. Every part of it must be on top and none of it cut off.

import { expect, test, type Page } from "@playwright/test";

async function open(page: Page) {
  await page.goto("/?replay=default-run");
  await page.locator("[data-desk]").first().waitFor();
}

async function addLine(page: Page) {
  await page.getByRole("button", { name: "生產線", exact: true }).click();
  await page.getByRole("button", { name: "新增一條線" }).click();
  await page.getByLabel(/^名稱/).fill("快線");
  await page.getByLabel(/^id/).fill("fast");
  for (let i = 0; i < 3; i++) await page.getByRole("button", { name: "加到最後" }).click();
  await page.getByRole("checkbox", { name: "緊急" }).click();
  await page.getByRole("button", { name: "新增", exact: true }).click();
  await expect(page.locator('[data-floor="fast"] [data-desk]')).toHaveCount(3);
  await page.keyboard.press("Escape");
  // The "line added" toast is meant to lie over everything; wait until it is gone.
  await expect(page.locator('[class*="_toast_"]')).toHaveCount(0);
}

/** Points of the card (a grid over its box) where something else is drawn, or that are cut off. */
async function hiddenPoints(page: Page) {
  const card = page.locator("[data-desk-card]");
  await expect(card).toBeVisible();
  await card.evaluate((el) => el.scrollIntoView({ block: "center", behavior: "instant" }));
  return card.evaluate((el) => {
    const box = el.getBoundingClientRect();
    const hidden: string[] = [];
    for (let i = 1; i < 12; i++) {
      for (let j = 1; j < 12; j++) {
        const x = box.left + (box.width * i) / 12;
        const y = box.top + (box.height * j) / 12;
        const top = document.elementFromPoint(x, y);
        if (!top || !el.contains(top)) hidden.push(`${i},${j}: ${top?.className ?? "nothing"}`);
      }
    }
    return hidden;
  });
}

test.beforeEach(async ({ context }) => {
  await context.routeWebSocket(/.*/, (ws) => void ws.close({ code: 1008, reason: "e2e: no backend" }));
  await context.route(
    (url) => (url.hostname !== "localhost" && url.hostname !== "127.0.0.1") || /^\/(api|ws)(\/|$)/.test(url.pathname),
    (route) => route.fulfill({ status: 503, body: "" }),
  );
});

for (const width of [1280, 800]) {
  test(`with two lines, each desk's card is whole and on top at ${width} px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 1000 });
    await open(page);
    await addLine(page);
    for (const floor of ["main", "fast"]) {
      const desks = page.locator(`[data-floor="${floor}"] [data-desk-button]`);
      for (let i = 0; i < (await desks.count()); i++) {
        await desks.nth(i).click();
        expect(await hiddenPoints(page), `${floor} desk ${i}`).toEqual([]);
        if (process.env.CARD_SHOTS) await page.screenshot({ path: `${process.env.CARD_SHOTS}/${width}-${floor}-${i}.png` });
        await page.keyboard.press("Escape");
      }
    }
  });
}

test("the note on a working desk stays in front of the desk while its card is open", async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 1000 });
  await open(page);
  const noteInFront = () =>
    page.evaluate(() => {
      const desk = document.querySelector('[data-desk][data-state="working"]');
      const button = desk?.querySelector<HTMLElement>("[data-desk-button]");
      if (!desk || !button) return "no working desk";
      if (!desk.querySelector("[data-desk-card]")) {
        button.click();
        return "opening the card";
      }
      const spot = desk.querySelector("[data-spot]")!.getBoundingClientRect();
      const notes = [...document.querySelectorAll<HTMLElement>('[class*="_note_"]')];
      const note = notes.find((n) => {
        const b = n.getBoundingClientRect();
        return Math.abs(b.left + b.width / 2 - spot.left) < 3 && Math.abs(b.top + b.height / 2 - spot.top) < 3;
      });
      if (!note) return "no note on the desk";
      note.style.pointerEvents = "auto"; // so elementFromPoint can see it
      const b = note.getBoundingClientRect();
      const top = document.elementFromPoint(b.left + b.width / 4, b.top + b.height / 2);
      note.style.pointerEvents = "";
      return note.contains(top) ? "in front" : `behind ${top?.getAttribute("class") ?? top?.tagName}`;
    });
  await expect.poll(noteInFront, { timeout: 20_000, intervals: [100] }).toBe("in front");
});

test("each line's tray counts its own finished tasks; a new line starts at 0", async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 1000 });
  await open(page);
  await addLine(page);
  const tray = (floor: string) => page.locator(`[data-floor="${floor}"] [data-kind="outbox"]`);
  await expect(tray("main").getByTestId("outbox-count")).not.toHaveText("0");
  await expect(tray("fast").getByTestId("outbox-count")).toHaveText("0");
  await expect(tray("fast")).not.toContainText("失敗");
  if (process.env.CARD_SHOTS) await page.screenshot({ path: `${process.env.CARD_SHOTS}/counts.png` });
});
