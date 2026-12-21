import { act, renderHook } from "@testing-library/react";
import { vi } from "vitest";
import { createLiveText, useLiveText, useTokens } from "./liveText";

const tok = (station: string, seq: number, text: string, attempt = 1, over: Partial<{ task_id: string; final: boolean; truncated: boolean; reset: boolean }> = {}) => ({
  task_id: "t1", station, attempt, seq, text, final: false, truncated: false, ...over,
});

describe("liveText store", () => {
  it("get returns '' for unknown stations; set/append/clear work", () => {
    const s = createLiveText();
    expect(s.get("pm")).toBe("");
    s.set("pm", "ab");
    s.append("pm", "cd");
    expect(s.get("pm")).toBe("abcd");
    s.clear("pm");
    expect(s.get("pm")).toBe("");
  });

  it("notifies subscribers on change only, and unsubscribe stops notifications", () => {
    const s = createLiveText();
    const l = vi.fn();
    const off = s.subscribe(l);
    s.set("pm", "a");
    s.set("pm", "a"); // same value
    s.clear("swe"); // nothing to clear
    expect(l).toHaveBeenCalledTimes(1);
    off();
    s.set("pm", "b");
    expect(l).toHaveBeenCalledTimes(1);
  });

  it("applyToken appends in seq order, drops duplicates and late tokens, restarts on a new attempt", () => {
    const s = createLiveText();
    s.applyToken(tok("swe", 1, "He"));
    s.applyToken(tok("swe", 2, "llo"));
    s.applyToken(tok("swe", 2, "llo")); // duplicate
    s.applyToken(tok("swe", 1, "He")); // late
    expect(s.tokens("swe")?.text).toBe("Hello");
    s.applyToken(tok("swe", 1, "Retry", 2)); // attempt 2 starts over
    expect(s.tokens("swe")?.text).toBe("Retry");
    s.applyToken(tok("qa", 1, "other"));
    expect(s.tokens("qa")?.text).toBe("other");
    // Token text is kept apart from the typewriter's.
    expect(s.get("swe")).toBe("");
  });

  it("a reset starts the text over within the same attempt; the final one says truncated", () => {
    const s = createLiveText();
    s.applyToken(tok("swe", 1, "I can partly"));
    s.applyToken(tok("swe", 2, "", 1, { reset: true }));
    s.applyToken(tok("swe", 3, "The answer"));
    expect(s.tokens("swe")).toMatchObject({ text: "The answer", attempt: 1, seq: 3, final: false, truncated: false });
    s.applyToken(tok("swe", 4, "", 1, { final: true, truncated: true }));
    expect(s.tokens("swe")).toMatchObject({ text: "The answer", final: true, truncated: true });
  });

  it("another task on the same desk starts over even at the same attempt and seq", () => {
    const s = createLiveText();
    s.applyToken(tok("swe", 1, "first task"));
    s.applyToken(tok("swe", 1, "second task", 1, { task_id: "t2" }));
    expect(s.tokens("swe")).toMatchObject({ taskId: "t2", text: "second task" });
  });

  it("interruptTokens marks text 中斷; startTokens drops old text but keeps this visit's", () => {
    const s = createLiveText();
    s.interruptTokens("swe"); // nothing to mark
    expect(s.tokens("swe")).toBeNull();
    s.applyToken(tok("swe", 1, "half"));
    s.startTokens("swe", "t1"); // the same visit: its early text stays
    expect(s.tokens("swe")?.text).toBe("half");
    s.interruptTokens("swe");
    expect(s.tokens("swe")?.interrupted).toBe(true);
    s.startTokens("swe", "t1"); // the next visit (a rework): the failed text goes
    expect(s.tokens("swe")).toBeNull();
    s.applyToken(tok("swe", 1, "done", 1, { final: true }));
    s.startTokens("swe", "t1"); // a finished visit goes too
    expect(s.tokens("swe")).toBeNull();
    s.applyToken(tok("swe", 1, "t1 text"));
    s.startTokens("swe", "t2"); // another task
    expect(s.tokens("swe")).toBeNull();
  });

  it("clearAll empties everything and notifies once", () => {
    const s = createLiveText();
    s.set("pm", "a");
    s.set("swe", "b");
    const l = vi.fn();
    s.subscribe(l);
    s.clearAll();
    expect(s.get("pm") + s.get("swe")).toBe("");
    expect(l).toHaveBeenCalledTimes(1);
    s.clearAll(); // already empty
    expect(l).toHaveBeenCalledTimes(1);
  });

  it("useLiveText re-renders only the subscribed station's hook", () => {
    const s = createLiveText();
    let pmRenders = 0;
    let sweRenders = 0;
    const pm = renderHook(() => { pmRenders++; return useLiveText(s, "pm"); });
    const swe = renderHook(() => { sweRenders++; return useLiveText(s, "swe"); });
    const [p0, w0] = [pmRenders, sweRenders];
    act(() => s.set("pm", "hi"));
    expect(pm.result.current).toBe("hi");
    expect(swe.result.current).toBe("");
    expect(pmRenders).toBeGreaterThan(p0);
    expect(sweRenders).toBe(w0);
  });

  it("useTokens follows one desk's token text and clearAll drops it", () => {
    const s = createLiveText();
    const swe = renderHook(() => useTokens(s, "swe"));
    expect(swe.result.current).toBeNull();
    act(() => s.applyToken(tok("swe", 1, "hi")));
    expect(swe.result.current?.text).toBe("hi");
    act(() => s.clearAll());
    expect(swe.result.current).toBeNull();
  });
});
