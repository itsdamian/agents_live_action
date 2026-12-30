// AC10 a–f (plan §11.6). jsdom cannot measure layout, touch areas or animations, so these run in
// a real browser against the recorded replays.

import { readFileSync } from "node:fs";
import { expect, test, type BrowserContext, type Page, type WebSocketRoute } from "@playwright/test";

const PHONE = { width: 375, height: 812 };
const DESKTOP = { width: 1280, height: 800 };
const VIEWPORTS = [
  ["phone 375×812", PHONE],
  ["desktop 1280×800", DESKTOP],
] as const;

// No network beyond the preview server: web fonts get an empty answer (so no console error and
// the fallback font is used), anything else off localhost is aborted. `vite preview` proxies /api
// and /ws to a backend on localhost:8001 (vite.config.ts), so those never leave the browser either:
// same-origin /api and /ws get a 503, and every WebSocket (any host) is closed by the harness
// without ever connecting. Returns the list of what was blocked.
async function offline(context: BrowserContext): Promise<string[]> {
  const blocked: string[] = [];
  await context.routeWebSocket(/.*/, (ws) => {
    blocked.push(`ws ${ws.url()}`);
    void ws.close({ code: 1008, reason: "e2e: no backend" });
  });
  await context.route(
    (url) => url.hostname !== "localhost" && url.hostname !== "127.0.0.1",
    (route) => {
      const host = new URL(route.request().url()).hostname;
      if (host === "fonts.googleapis.com") return route.fulfill({ status: 200, contentType: "text/css", body: "" });
      return route.abort("blockedbyclient");
    },
  );
  await context.route(
    (url) => (url.hostname === "localhost" || url.hostname === "127.0.0.1") && /^\/(api|ws)(\/|$)/.test(url.pathname),
    (route) => {
      blocked.push(`${route.request().method()} ${route.request().url()}`);
      return route.fulfill({ status: 503, contentType: "application/json", body: JSON.stringify({ detail: "e2e: no backend" }) });
    },
  );
  return blocked;
}
test.beforeEach(async ({ context }) => {
  await offline(context);
});

async function open(page: Page, replay: string) {
  await page.goto(`/?replay=${replay}`);
  await page.locator("[data-desk]").first().waitFor();
}

/** Close whatever panel is open (Escape works in both the full-screen and the inline sheet). */
async function closePanel(page: Page) {
  await page.keyboard.press("Escape");
  await expect(page.locator("[data-sheet]")).toHaveCount(0);
}

const overflow = (page: Page) => page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);

test.describe("AC10 a: no horizontal scrollbar", () => {
  for (const [label, viewport] of VIEWPORTS) {
    for (const replay of ["default-run", "crowded", "crowded-3x8", "gate", "recorded-mvp", "recorded-parallel", "recorded-session", "tokens"]) {
      test(`${replay} at ${label}`, async ({ page }) => {
        await page.setViewportSize(viewport);
        await open(page, replay);
        await page.waitForTimeout(500);
        expect(await overflow(page)).toBeLessThanOrEqual(0);
      });
    }
    test(`panels stay inside the screen at ${label}`, async ({ page }) => {
      await page.setViewportSize(viewport);
      await open(page, "default-run");
      for (const name of ["派一張任務", "新增 agent", "生產線", "機房"]) {
        await page.getByRole("button", { name: new RegExp(`^${name}`) }).click();
        expect(await overflow(page), name).toBeLessThanOrEqual(0);
        await closePanel(page);
      }
      await page.getByRole("button", { name: /^完成：/ }).click();
      await page.locator("button[data-status]").first().waitFor();
      expect(await overflow(page), "便條牆").toBeLessThanOrEqual(0);
      await page.locator("button[data-status]").first().click();
      expect(await overflow(page), "任務詳情").toBeLessThanOrEqual(0);
    });
  }
});

interface Small {
  what: string;
  w: number;
  h: number;
}

/**
 * Clickable elements (buttons, links, tabs, form fields) whose touch area is smaller than 44×44
 * CSS px. A checkbox or radio counts its whole <label>, which is what a finger hits.
 */
async function tooSmall(page: Page): Promise<Small[]> {
  return page.evaluate(() => {
    const out: Small[] = [];
    const selector = 'button, a[href], [role="tab"], summary, input:not([type="hidden"]), select, textarea';
    for (const field of document.querySelectorAll<HTMLElement>(selector)) {
      const box = field instanceof HTMLInputElement && (field.type === "checkbox" || field.type === "radio") ? field.closest("label") : null;
      const el = box ?? field;
      const r = el.getBoundingClientRect();
      if (r.width === 0 || r.height === 0) continue; // not rendered
      if (r.width < 43.5 || r.height < 43.5) {
        const name = field.getAttribute("aria-label") ?? field.getAttribute("name") ?? el.textContent ?? "";
        out.push({ what: `${field.tagName.toLowerCase()} "${name.trim().slice(0, 24)}"`, w: Math.round(r.width * 10) / 10, h: Math.round(r.height * 10) / 10 });
      }
    }
    return out;
  });
}

test.describe("AC10 b: touch targets are at least 44×44", () => {
  for (const [label, viewport] of VIEWPORTS) {
    test(`stage, gate and main buttons at ${label}`, async ({ page }) => {
      await page.setViewportSize(viewport);
      await open(page, "gate"); // a desk waiting at the approval gate, with × on every desk
      await page.getByRole("button", { name: "可以" }).waitFor();
      expect(await page.getByRole("button", { name: /^請 .* 離開$/ }).count()).toBeGreaterThan(0);
      expect(await tooSmall(page)).toEqual([]);
    });

    test(`the reject note form at ${label}`, async ({ page }) => {
      await page.setViewportSize(viewport);
      await open(page, "gate");
      await page.getByRole("button", { name: "重做" }).click();
      await page.getByRole("button", { name: "送出重做" }).waitFor();
      expect(await tooSmall(page)).toEqual([]);
    });

    test(`note wall cards, chips and task detail at ${label}`, async ({ page }) => {
      await page.setViewportSize(viewport);
      await open(page, "default-run");
      await page.getByRole("button", { name: /^完成：/ }).click();
      await page.locator("button[data-status]").first().waitFor();
      expect(await tooSmall(page)).toEqual([]);
      await page.locator("button[data-status]").first().click();
      await page.getByRole("tab", { name: "概況" }).waitFor();
      expect(await tooSmall(page)).toEqual([]);
    });

    test(`the desk's recent-actions card at ${label}`, async ({ page }) => {
      await page.setViewportSize(viewport);
      await open(page, "default-run");
      const desk = page.getByRole("button", { name: /^看 .* 最近的動作$/ }).first();
      await desk.click();
      // A popover beside the desk on wide screens, a full-screen sheet on phones.
      const card = page.locator("[data-desk-card], [data-sheet]");
      await expect(card).toBeVisible();
      expect(await tooSmall(page)).toEqual([]);
      expect(await overflow(page)).toBeLessThanOrEqual(0);
      await page.keyboard.press("Escape");
      await expect(card).toHaveCount(0);
    });

    test(`forms and the machine room at ${label}`, async ({ page }) => {
      await page.setViewportSize(viewport);
      await open(page, "custom-lineup");
      await page.getByRole("button", { name: "派一張任務" }).click();
      await page.locator("[data-sheet] textarea, [data-sheet] input").first().waitFor();
      expect(await tooSmall(page)).toEqual([]);
      await closePanel(page);
      await page.getByRole("button", { name: "新增 agent" }).click();
      expect(await tooSmall(page)).toEqual([]);
      await closePanel(page);
      await page.getByRole("button", { name: /^機房/ }).click();
      expect(await tooSmall(page)).toEqual([]);
    });
  }
});

/**
 * Share of each "×" (請 … 離開) whose box actually reaches the button when tapped: a 9×9 grid of
 * points inside it, each checked with elementFromPoint. Anything drawn on top (the model badge,
 * a neighbour) shows up as a miss.
 */
async function removeHitMisses(page: Page): Promise<string[]> {
  return page.evaluate(() => {
    const out: string[] = [];
    for (const x of document.querySelectorAll<HTMLElement>('button[aria-label^="請 "][aria-label$=" 離開"]')) {
      x.scrollIntoView({ block: "center", inline: "center" });
      const r = x.getBoundingClientRect();
      let miss = 0;
      const N = 9;
      for (let i = 0; i < N; i++) {
        for (let j = 0; j < N; j++) {
          const px = r.left + 0.5 + ((r.width - 1) * i) / (N - 1);
          const py = r.top + 0.5 + ((r.height - 1) * j) / (N - 1);
          const hit = document.elementFromPoint(px, py);
          if (!hit || !x.contains(hit)) miss++;
        }
      }
      if (miss > 0) out.push(`${x.getAttribute("aria-label")}: ${Math.round((100 * (N * N - miss)) / (N * N))}% reachable`);
    }
    return out;
  });
}

/**
 * Pairs of touch targets closer than 8 CSS px to each other (plan §11.5), overlaps included.
 * Only rendered targets count (inside the modal sheet when one covers the page); a target inside
 * another is not a pair.
 */
async function tooClose(page: Page): Promise<string[]> {
  return page.evaluate(() => {
    const selector = 'button, a[href], [role="tab"], summary, input:not([type="hidden"]), select, textarea';
    const scope = document.querySelector('[role="dialog"][aria-modal="true"]') ?? document;
    const els = [...scope.querySelectorAll<HTMLElement>(selector)].filter((el) => {
      const r = el.getBoundingClientRect();
      return r.width > 1 && r.height > 1 && getComputedStyle(el).visibility !== "hidden";
    });
    const label = (el: HTMLElement) => `${el.tagName.toLowerCase()} "${(el.getAttribute("aria-label") ?? el.textContent ?? "").trim().slice(0, 16)}"`;
    const out: string[] = [];
    for (let i = 0; i < els.length; i++) {
      for (let j = i + 1; j < els.length; j++) {
        const a = els[i]!;
        const b = els[j]!;
        if (a.contains(b) || b.contains(a)) continue;
        // a field and its own label text are one control
        if (a.closest("label") && a.closest("label") === b.closest("label")) continue;
        const ra = a.getBoundingClientRect();
        const rb = b.getBoundingClientRect();
        const dx = Math.max(rb.left - ra.right, ra.left - rb.right);
        const dy = Math.max(rb.top - ra.bottom, ra.top - rb.bottom);
        const gap = Math.max(dx, dy);
        if (gap < 7.5) out.push(`${label(a)} ↔ ${label(b)}: ${Math.round(gap * 10) / 10}px`);
      }
    }
    return out;
  });
}

test.describe("AC10 b: the × on each desk and spacing between targets", () => {
  for (const [label, viewport] of VIEWPORTS) {
    // `crowded` seats a one-character name (「筆」): on a compact floor its model badge then reaches
    // into the ×'s 44 px box, so this only passes while the badge lets taps through.
    for (const replay of ["crowded", "gate", "default-run"]) {
      test(`nothing covers the × (${replay}) at ${label}`, async ({ page }) => {
        await page.setViewportSize(viewport);
        await open(page, replay);
        await page.waitForTimeout(800); // the walk-in animation has ended
        expect(await page.getByRole("button", { name: /^請 .* 離開$/ }).count()).toBeGreaterThan(0);
        expect(await removeHitMisses(page)).toEqual([]);
      });
    }

    test(`targets are at least 8 px apart on a crowded stage at ${label}`, async ({ page }) => {
      await page.setViewportSize(viewport);
      await open(page, "crowded");
      await page.waitForTimeout(800);
      expect(await tooClose(page)).toEqual([]);
    });

    test(`targets are at least 8 px apart on the stage and at the gate at ${label}`, async ({ page }) => {
      await page.setViewportSize(viewport);
      await open(page, "gate");
      await page.getByRole("button", { name: "可以" }).waitFor();
      await page.waitForTimeout(800);
      expect(await tooClose(page)).toEqual([]);
      await page.getByRole("button", { name: "重做" }).click();
      await page.getByRole("button", { name: "送出重做" }).waitFor();
      expect(await tooClose(page)).toEqual([]);
    });

    test(`targets are at least 8 px apart on the note wall and in task detail at ${label}`, async ({ page }) => {
      await page.setViewportSize(viewport);
      await open(page, "default-run");
      await page.getByRole("button", { name: /^完成：/ }).click();
      await page.locator("button[data-status]").first().waitFor();
      expect(await tooClose(page)).toEqual([]);
      await page.locator("button[data-status]").first().click();
      await page.getByRole("tab", { name: "概況" }).waitFor();
      expect(await tooClose(page)).toEqual([]);
    });
  }
});

test.describe("AC10 c: reduced motion", () => {
  test.use({ reducedMotion: "reduce" });

  test("characters and the note do not animate, and the bubble text appears at once", async ({ page }) => {
    await page.setViewportSize(DESKTOP);
    // Record every text the PM bubble ever shows on screen. Only the visible span: while typing,
    // the bubble also holds the whole sentence for screen readers, which is not what a person sees.
    await page.addInitScript(() => {
      const seen = new Set<string>();
      (window as unknown as { __bubbleTexts: Set<string> }).__bubbleTexts = seen;
      const record = () => {
        const t = document.querySelector('[data-desk="pm"] [data-bubble-text]')?.textContent;
        if (t) seen.add(t);
      };
      new MutationObserver(record).observe(document, { subtree: true, childList: true, characterData: true });
    });
    await open(page, "default-run");

    await expect(page.locator('[data-desk="pm"][data-state="working"]')).toBeVisible();
    const full = "讀任務：「加登入頁」";
    await expect(page.locator('[data-desk="pm"]').getByText(full, { exact: true })).toBeVisible();

    const animated = await page.evaluate(() => {
      const els = [...document.querySelectorAll("[data-desk], [data-desk] *, [data-task]")];
      return els.filter((e) => e.getAnimations().length > 0).map((e) => e.tagName + "." + e.getAttribute("class"));
    });
    expect(animated).toEqual([]);

    // The note moves desk to desk without a flight.
    await expect(page.locator('[data-task][data-at="swe"]')).toBeVisible({ timeout: 15_000 });
    expect(await page.evaluate(() => document.querySelector("[data-task]")!.getAnimations().length)).toBe(0);

    const texts = await page.evaluate(() => [...(window as unknown as { __bubbleTexts: Set<string> }).__bubbleTexts]);
    expect(texts, "the recorder saw the bubble").toContain(full);
    const partial = texts.filter((t) => t !== full && t.length > 0 && full.startsWith(t));
    expect(partial).toEqual([]);
  });

  test("the same page does animate without the preference (so the check above measures something)", async ({ browser }) => {
    const context = await browser.newContext({ viewport: DESKTOP, reducedMotion: "no-preference" });
    await offline(context);
    const page = await context.newPage();
    await open(page, "default-run");
    await expect(page.locator('[data-desk="pm"][data-state="working"]')).toBeVisible();
    const n = await page.evaluate(() => [...document.querySelectorAll('[data-desk="pm"] svg *')].reduce((sum, e) => sum + e.getAnimations().length, 0));
    expect(n).toBeGreaterThan(0);
    await context.close();
  });
});

interface Box {
  id: string;
  left: number;
  top: number;
  right: number;
  bottom: number;
}

async function deskBoxes(page: Page): Promise<Box[]> {
  return page.evaluate(() =>
    [...document.querySelectorAll<HTMLElement>("[data-desk]")].map((el, i) => {
      const r = el.getBoundingClientRect();
      return { id: `${el.dataset.desk}#${i}`, left: r.left, top: r.top, right: r.right, bottom: r.bottom };
    }),
  );
}

function expectApartAndOnScreen(boxes: Box[], inner: number): void {
  for (const b of boxes) {
    expect(b.left, `${b.id} left`).toBeGreaterThanOrEqual(0);
    expect(b.right, `${b.id} right`).toBeLessThanOrEqual(inner + 0.5);
  }
  const overlaps: string[] = [];
  for (let i = 0; i < boxes.length; i++) {
    for (let j = i + 1; j < boxes.length; j++) {
      const a = boxes[i]!;
      const b = boxes[j]!;
      const apart = a.right <= b.left + 0.5 || b.right <= a.left + 0.5 || a.bottom <= b.top + 0.5 || b.bottom <= a.top + 0.5;
      if (!apart) overlaps.push(`${a.id} × ${b.id}`);
    }
  }
  expect(overlaps).toEqual([]);
}

test.describe("AC10 d: desks never overlap and stay on screen", () => {
  const cases = [
    ["one line of 8", "crowded", 8],
    ["3 lines × 8", "crowded-3x8", 24],
  ] as const;
  for (const [label, viewport] of VIEWPORTS) {
    for (const [name, replay, count] of cases) {
      test(`${name} at ${label}`, async ({ page }) => {
        await page.setViewportSize(viewport);
        await open(page, replay);
        await page.waitForTimeout(300);
        // On a phone several floors are tabs, one floor at a time (plan §11.5): measure each tab.
        const tabs = page.getByRole("tab");
        const floors = viewport === PHONE && count > 8 ? await tabs.count() : 1;
        if (viewport === PHONE && count > 8) expect(floors).toBe(3);
        let seen = 0;
        for (let f = 0; f < floors; f++) {
          if (floors > 1) {
            await tabs.nth(f).click();
            await expect(tabs.nth(f)).toHaveAttribute("aria-selected", "true");
            await page.waitForTimeout(100);
          }
          const boxes = await deskBoxes(page);
          seen += boxes.length;
          expectApartAndOnScreen(boxes, viewport.width);
        }
        expect(seen).toBe(count);
      });
    }
  }
});

test.describe("AC10 e: panels are full screen on a phone", () => {
  test("note wall and task detail cover the screen and close with 返回", async ({ page }) => {
    await page.setViewportSize(PHONE);
    await open(page, "default-run");

    await page.getByRole("button", { name: /^完成：/ }).click();
    const wall = page.getByRole("dialog", { name: "便條牆" });
    await expect(wall).toBeVisible();
    const rect = await wall.evaluate((el) => {
      const r = el.getBoundingClientRect();
      return { left: r.left, top: r.top, width: r.width, height: r.height, iw: window.innerWidth, ih: window.innerHeight };
    });
    expect(rect).toMatchObject({ left: 0, top: 0 });
    expect(rect.width).toBeCloseTo(rect.iw, 0);
    expect(rect.height).toBeCloseTo(rect.ih, 0);

    await page.getByRole("button", { name: "返回" }).click();
    await expect(page.getByRole("dialog")).toHaveCount(0);

    // task detail
    await page.getByRole("button", { name: /^完成：/ }).click();
    await page.locator("button[data-status]").first().click();
    const detail = page.getByRole("dialog", { name: "任務詳情" });
    await expect(detail).toBeVisible();
    expect(await detail.evaluate((el) => Math.round(el.getBoundingClientRect().height) === window.innerHeight)).toBe(true);
    await page.keyboard.press("Escape");
    await expect(page.getByRole("dialog")).toHaveCount(0);
  });

  test("the page behind a full-screen panel cannot be reached with Tab", async ({ page }) => {
    await page.setViewportSize(PHONE);
    await open(page, "default-run");
    await page.getByRole("button", { name: "派一張任務" }).click();
    const dialog = page.getByRole("dialog", { name: "派一張任務" });
    await expect(dialog).toBeVisible();
    for (let i = 0; i < 12; i++) {
      await page.keyboard.press("Tab");
      expect(await page.evaluate(() => !!document.activeElement?.closest('[role="dialog"]'))).toBe(true);
    }
  });

  test("on a wide screen the same panels are inline, with a 關閉 button", async ({ page }) => {
    await page.setViewportSize(DESKTOP);
    await open(page, "default-run");
    await page.getByRole("button", { name: /^完成：/ }).click();
    await expect(page.getByRole("region", { name: "便條牆" })).toBeVisible();
    await expect(page.getByRole("dialog")).toHaveCount(0);
    await page.getByRole("button", { name: "關閉" }).click();
    await expect(page.getByRole("region", { name: "便條牆" })).toHaveCount(0);
  });
});

test.describe("AC10 f: keyboard", () => {
  for (const [label, viewport] of VIEWPORTS) {
    test(`the gate is reachable with Tab and answered with Enter at ${label}`, async ({ page }) => {
      await page.setViewportSize(viewport);
      await open(page, "gate");
      await page.getByRole("button", { name: "可以" }).waitFor();

      let reached = false;
      for (let i = 0; i < 40 && !reached; i++) {
        await page.keyboard.press("Tab");
        reached = await page.evaluate(() => document.activeElement?.textContent?.trim() === "可以");
      }
      expect(reached, "Tab reaches 可以").toBe(true);

      // focus is visible
      const outline = await page.evaluate(() => {
        const el = document.activeElement as HTMLElement;
        const cs = getComputedStyle(el);
        return { focusVisible: el.matches(":focus-visible"), style: cs.outlineStyle, width: parseFloat(cs.outlineWidth) };
      });
      expect(outline.focusVisible).toBe(true);
      expect(outline.style).not.toBe("none");
      expect(outline.width).toBeGreaterThanOrEqual(2);

      await page.keyboard.press("Enter");
      await expect(page.getByRole("button", { name: "可以" })).toHaveCount(0);
      await expect(page.locator('[data-desk="qa"]')).not.toHaveAttribute("data-state", "waiting");
    });
  }

  test("重做 opens the note field with Enter, Escape closes it again", async ({ page }) => {
    await page.setViewportSize(DESKTOP);
    await open(page, "gate");
    await page.getByRole("button", { name: "重做" }).focus();
    await page.keyboard.press("Enter");
    await expect(page.getByLabel("哪裡要改？（選填）")).toBeFocused();
    await page.keyboard.press("Escape");
    await expect(page.getByRole("button", { name: "可以" })).toBeVisible();
  });
});

test("no console errors or warnings while a replay plays", async ({ page }) => {
  const problems: string[] = [];
  page.on("console", (m) => {
    if (m.type() === "error" || m.type() === "warning") problems.push(`${m.type()}: ${m.text()}`);
  });
  page.on("pageerror", (e) => problems.push(`pageerror: ${e.message}`));
  await page.setViewportSize(DESKTOP);
  await page.goto("/?replay=default-run&speed=4");
  await page.locator("[data-desk]").first().waitFor();
  await page.waitForTimeout(8_000);
  expect(problems).toEqual([]);
});

test("recorded-mvp (real backend) plays to the end: clean console, both tasks done, every desk idle", async ({ page }) => {
  const problems: string[] = [];
  page.on("console", (m) => {
    if (m.type() === "error" || m.type() === "warning") problems.push(`${m.type()}: ${m.text()}`);
  });
  page.on("pageerror", (e) => problems.push(`pageerror: ${e.message}`));
  await page.setViewportSize(DESKTOP);
  await page.goto("/?replay=recorded-mvp&speed=8"); // 42.8 s recorded → about 5.4 s
  await page.locator("[data-desk]").first().waitFor();

  // The custom check seat joins the line, and the gate shows its buttons twice (reject, then approve).
  await expect(page.locator('[data-desk="security"]')).toBeVisible();
  await expect(page.getByTestId("stat-completed")).toHaveText("2", { timeout: 15_000 });
  await expect(page.getByTestId("stat-reworks")).toHaveText("3");
  await expect(page.getByTestId("stat-in-flight")).toHaveText("0");
  await expect(page.getByRole("button", { name: "可以" })).toHaveCount(0);
  // No desk is left working at the end (the late last-phase case itself is covered by reducer.test.ts:
  // at speed 8 it lands inside deskMachine's DONE_IGNORE_MS window anyway).
  await expect(page.locator("[data-desk]")).toHaveCount(4);
  await expect(page.locator('[data-desk][data-state="idle"]')).toHaveCount(4, { timeout: 5_000 });
  expect(problems).toEqual([]);
});

test("recorded-exec (fake runner) plays to the end: sandbox badge, per-command progress, one rework, clean console", async ({ page }) => {
  const problems: string[] = [];
  page.on("console", (m) => {
    if (m.type() === "error" || m.type() === "warning") problems.push(`${m.type()}: ${m.text()}`);
  });
  page.on("pageerror", (e) => problems.push(`pageerror: ${e.message}`));
  await page.setViewportSize(DESKTOP);
  await page.goto("/?replay=recorded-exec&speed=2"); // 21 s recorded → about 10 s
  const runner = page.locator('[data-desk="runner"]');
  await expect(runner).toBeVisible();
  await expect(runner.locator("[data-model]")).toHaveText("沙盒");
  await expect(runner.locator("svg[data-look='visor']")).toBeVisible();
  // The bubble types its text out, so the status line (instant) is what a poll can rely on; the
  // command texts themselves are checked in reducer.test.ts and in tests/exec.
  await expect(runner).toHaveAttribute("aria-label", "執行：沙盒執行中", { timeout: 15_000 });
  await expect(page.getByTestId("stat-reworks")).toHaveText("1", { timeout: 15_000 });
  await expect(page.getByTestId("stat-completed")).toHaveText("1", { timeout: 15_000 });
  await expect(page.locator('[data-desk][data-state="idle"]')).toHaveCount(4, { timeout: 5_000 });
  expect(problems).toEqual([]);
});

test("recorded-session: the subagents come and go, the cost shows, the task ends, clean console", async ({ page }) => {
  const problems: string[] = [];
  page.on("console", (m) => {
    if (m.type() === "error" || m.type() === "warning") problems.push(`${m.type()}: ${m.text()}`);
  });
  page.on("pageerror", (e) => problems.push(`pageerror: ${e.message}`));
  await page.setViewportSize(DESKTOP);
  await page.goto("/?replay=recorded-session&speed=2");
  await expect(page.locator("[data-sub]")).toHaveCount(3);
  await expect(page.locator("[data-session-meter]")).toContainText("上限 $2.00");
  await expect(page.getByRole("button", { name: "中止" })).toHaveCount(0); // nothing to stop in a recording
  await expect(page.getByTestId("stat-completed")).toHaveText("1", { timeout: 20_000 });
  await expect(page.locator("[data-sub]")).toHaveCount(0);
  expect(problems).toEqual([]);
});

test("recorded-exec: the finished task opens from the note wall with its two execution passes", async ({ page }) => {
  await page.setViewportSize(DESKTOP);
  await page.goto("/?replay=recorded-exec&speed=8");
  await expect(page.getByTestId("stat-completed")).toHaveText("1", { timeout: 15_000 });
  await page.getByRole("button", { name: /^完成：/ }).click();
  const card = page.locator("[data-task]", { hasText: "加上問候函式" }).first();
  await expect(card.locator("[data-passed]")).toHaveAttribute("data-passed", "true");
  await card.click();
  await page.getByRole("tab", { name: "執行報告" }).click();
  const panel = page.getByRole("tabpanel");
  await expect(panel.getByRole("region", { name: /第 \d 次執行/ })).toHaveCount(2);
  await expect(panel.getByRole("region", { name: /第 1 次執行/ })).toContainText("沒通過");
  await expect(panel.getByRole("region", { name: /第 2 次執行/ })).toContainText("通過");
});

test("phone width: the trays share the first row and the desks sit two to a row below", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 812 });
  await open(page, "default-run");
  const box = async (sel: string) => (await page.locator(sel).first().boundingBox())!;
  const inbox = await box('[data-kind="inbox"]');
  const outbox = await box('[data-kind="outbox"]');
  const pm = await box('[data-desk="pm"]');
  const swe = await box('[data-desk="swe"]');
  const qa = await box('[data-desk="qa"]');
  expect(Math.abs(inbox.y - outbox.y)).toBeLessThan(2);
  expect(inbox.x).toBeLessThan(outbox.x);
  expect(pm.y).toBeGreaterThan(inbox.y + inbox.height - 1); // the desks start below the trays
  expect(Math.abs(pm.y - swe.y)).toBeLessThan(2); // two desks share a row
  expect(qa.y).toBeGreaterThan(pm.y + 50); // the third wraps
  expect(await overflow(page)).toBeLessThanOrEqual(0);
});

test("the harness keeps /api and /ws away from any real backend", async ({ browser }) => {
  // `vite preview` proxies /api and /ws to localhost:8001; a backend running there must not answer.
  const context = await browser.newContext();
  const blocked = await offline(context);
  const page = await context.newPage();
  await open(page, "default-run");
  const result = await page.evaluate(async () => {
    const api = await fetch("/api/projects").then(
      async (r) => ({ status: r.status, body: await r.text() }),
      (e: unknown) => ({ status: 0, body: String(e) }),
    );
    const ws = await new Promise<string>((resolve) => {
      const socket = new WebSocket(`${location.origin.replace(/^http/, "ws")}/ws/projects/example-project`);
      socket.onopen = () => {
        resolve("open");
        socket.close();
      };
      socket.onclose = () => resolve("closed");
      setTimeout(() => resolve("timeout"), 5000);
    });
    return { api, ws };
  });
  expect(result.api.status).toBe(503);
  expect(result.api.body).toContain("e2e: no backend");
  expect(result.ws).toBe("closed");
  expect(blocked).toEqual(expect.arrayContaining([expect.stringMatching(/^GET .*\/api\/projects$/), expect.stringMatching(/^ws .*\/ws\/projects\/example-project$/)]));
  await context.close();
});

test("after a reconnect, the announcer says once how many gates are waiting", async ({ page }) => {
  // A stand-in backend on this page's /ws only (page routes win over the harness's context route):
  // every connection gets gate.jsonl's snapshot, which holds one task at the approval gate.
  const gateSnapshot = readFileSync(new URL("../../public/replay/gate.jsonl", import.meta.url), "utf8").split("\n")[0]!;
  const { t: _t, ...frame } = JSON.parse(gateSnapshot) as { t: number; event: string; data: unknown };
  void _t;
  expect(frame.event).toBe("snapshot");
  const sockets: WebSocketRoute[] = [];
  await page.routeWebSocket(/\/ws\/example-project$/, (ws) => {
    sockets.push(ws);
    ws.send(JSON.stringify(frame));
  });
  await page.setViewportSize(DESKTOP);
  await page.goto("/?project=example-project");
  await page.getByRole("button", { name: "可以" }).waitFor();
  const announcer = page.getByTestId("announcer");
  await page.waitForTimeout(300);
  await expect(announcer, "the page's first snapshot is not news").toHaveText("");

  await sockets[0]!.close({ code: 1011, reason: "e2e: server restart" });
  await expect.poll(() => sockets.length, { timeout: 10_000 }).toBe(2); // the client's 2 s backoff
  await expect(announcer).toHaveText("有 1 張在等你點頭");
});

