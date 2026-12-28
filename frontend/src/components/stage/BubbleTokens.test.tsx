// The bubble while an agent streams its answer (F13): the token text replaces the phase text while
// the desk works, a failure keeps it marked （中斷）, text past the cap ends …（以下省略）, and under
// reduced motion the text is replaced at most every 500 ms.

import { act, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, vi } from "vitest";
import { StaticFactoryProvider } from "../../state/FactoryProvider";
import { createLiveText, type LiveTextStore } from "../../state/liveText";
import { initialState } from "../../state/reducer";
import type { DeskStateName } from "../../state/deskMachine";
import { Bubble, INTERRUPTED_MARK, REDUCED_TOKEN_MS, TRUNCATED_MARK } from "./Bubble";

let reduced = false;
beforeEach(() => {
  vi.useFakeTimers();
  reduced = false;
  vi.stubGlobal("matchMedia", () => ({ get matches() { return reduced; }, addEventListener: () => {}, removeEventListener: () => {} }));
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

const tok = (seq: number, text: string, over: Partial<{ attempt: number; final: boolean; truncated: boolean; reset: boolean }> = {}) => ({
  task_id: "t1", station: "swe", attempt: 1, seq, text, final: false, truncated: false, ...over,
});

function mount(live: LiveTextStore, state: DeskStateName = "working", text = "思考中…（mock-model）") {
  const ui = (s: DeskStateName) => (
    <StaticFactoryProvider state={initialState("demo")} env={{ liveText: live }}>
      <Bubble deskId="swe" state={s} text={text} typed={s === "working"} />
    </StaticFactoryProvider>
  );
  const r = render(ui(state));
  return { ...r, to: (s: DeskStateName) => r.rerender(ui(s)) };
}
const shown = () => document.querySelector("[data-bubble-text]")!.textContent;
const bubble = () => document.querySelector("[data-state]") as HTMLElement;
const tick = (ms: number) => act(() => { vi.advanceTimersByTime(ms); });

describe("Bubble with streamed tokens", () => {
  it("shows the phase text until the first token, then the token text as it grows", () => {
    const live = createLiveText();
    mount(live);
    tick(2000);
    expect(shown()).toBe("思考中…（mock-model）");
    act(() => live.applyToken(tok(1, "第一段")));
    expect(shown()).toBe("第一段");
    expect(bubble().dataset.tokens).toBe("streaming");
    act(() => live.applyToken(tok(2, "，第二段")));
    expect(shown()).toBe("第一段，第二段");
    // A screen reader gets the phase text, not the stream.
    expect(screen.getByText("思考中…（mock-model）")).toBeInTheDocument();
  });

  it("only the last lines fit in the bubble", () => {
    const live = createLiveText();
    mount(live);
    act(() => live.applyToken(tok(1, "1\n2\n3\n4\n5\n6\n")));
    expect(shown()!.split("\n").length).toBeLessThan(6);
    expect(shown()!.endsWith("6")).toBe(true);
  });

  it("blank lines never push the text out: a failure right after one still shows what was said", () => {
    const live = createLiveText();
    mount(live);
    act(() => live.applyToken(tok(1, "the answer\n\n\n")));
    expect(shown()).toBe("the answer");
    act(() => live.interruptTokens("swe"));
    expect(shown()).toBe(`the answer${INTERRUPTED_MARK}`);
  });

  it("a reset clears what was shown", () => {
    const live = createLiveText();
    mount(live);
    tick(2000); // the phase text fully typed
    act(() => live.applyToken(tok(1, "declined start")));
    act(() => live.applyToken(tok(2, "", { reset: true })));
    expect(shown()).toBe("思考中…（mock-model）"); // nothing streamed since: back to the phase text
    act(() => live.applyToken(tok(3, "fallback answer")));
    expect(shown()).toBe("fallback answer");
  });

  it("a reset on the final event (past the cap) clears the declined text too", () => {
    const live = createLiveText();
    mount(live);
    tick(2000);
    act(() => live.applyToken(tok(1, "declined start")));
    act(() => live.applyToken(tok(40, "", { final: true, truncated: true, reset: true })));
    expect(shown()).toBe("思考中…（mock-model）");
  });

  it("a new attempt starts over", () => {
    const live = createLiveText();
    mount(live);
    act(() => live.applyToken(tok(1, "first try")));
    act(() => live.applyToken(tok(1, "second", { attempt: 2 })));
    expect(shown()).toBe("second");
  });

  it("text past the cap ends with …（以下省略）", () => {
    const live = createLiveText();
    mount(live);
    act(() => live.applyToken(tok(1, "long text")));
    act(() => live.applyToken(tok(40, "", { final: true, truncated: true })));
    expect(shown()).toBe(`long text${TRUNCATED_MARK}`);
  });

  it("once the desk is done the phase text is back; a failure keeps the text, marked （中斷）", () => {
    const live = createLiveText();
    const r = mount(live);
    act(() => live.applyToken(tok(1, "partial")));
    act(() => live.applyToken(tok(2, "", { final: true })));
    r.to("idle");
    expect(bubble().dataset.tokens).toBeUndefined();

    act(() => live.startTokens("swe", "t2"));
    r.to("working");
    act(() => live.applyToken({ ...tok(1, "half an answer"), task_id: "t2" }));
    act(() => live.interruptTokens("swe"));
    r.to("idle");
    expect(shown()).toBe(`half an answer${INTERRUPTED_MARK}`);
    expect(bubble().dataset.tokens).toBe("interrupted");
    expect(screen.getByText(/（中斷）$/, { selector: "span:not([data-bubble-text], [data-bubble-text] *)" })).toBeInTheDocument();
  });

  it("under reduced motion the text is replaced at most every 500 ms", () => {
    reduced = true;
    const live = createLiveText();
    mount(live);
    act(() => live.applyToken(tok(1, "a")));
    expect(shown()).toBe("a"); // the first one at once
    act(() => live.applyToken(tok(2, "b")));
    act(() => live.applyToken(tok(3, "c")));
    tick(REDUCED_TOKEN_MS - 50);
    expect(shown()).toBe("a");
    tick(60);
    expect(shown()).toBe("abc"); // the whole text at once, not token by token
  });
});
