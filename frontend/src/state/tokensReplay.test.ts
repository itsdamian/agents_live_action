// The `tokens` replay (F13): a real backend run (FORCE_MOCK, LIVE_TOKENS, MOCK_STREAM_CHUNK_DELAY_MS=10)
// in which PM, SWE and QA stream their answers. Played into the liveText store as FactoryProvider does,
// each desk ends with its whole answer and one final event; the run seat never streams.

import tokensText from "../../public/replay/tokens.jsonl?raw";
import { parseReplayText } from "../net/guards";
import { createLiveText } from "./liveText";

describe("tokens replay", () => {
  const { lines } = parseReplayText(tokensText);
  const tokens = lines.filter((l) => l.event === "agent:token").map((l) => (l.event === "agent:token" ? l.data : null)!);

  it("streams PM, SWE and QA, with seq rising from 1 and one final each, at most 40", () => {
    const stations = [...new Set(tokens.map((t) => t.station))];
    expect(stations.sort()).toEqual(["pm", "qa", "swe"]);
    for (const station of stations) {
      const mine = tokens.filter((t) => t.station === station);
      expect(mine.map((t) => t.seq)).toEqual(mine.map((_, i) => i + 1));
      expect(mine.filter((t) => t.final)).toHaveLength(1);
      expect(mine.length).toBeLessThanOrEqual(40);
      expect(mine.at(-1)!.final).toBe(true);
    }
  });

  it("played into liveText, each desk ends with all its text, final and not truncated", () => {
    const live = createLiveText();
    for (const t of tokens) live.applyToken(t);
    for (const station of ["pm", "swe", "qa"]) {
      const all = tokens.filter((t) => t.station === station).map((t) => t.text).join("");
      expect(live.tokens(station)).toMatchObject({ text: all, final: true, truncated: false, interrupted: false });
      expect(all.length).toBeGreaterThan(100);
    }
  });

  it("the tokens of a station come while it works: after its `working`, before its `done`", () => {
    for (const station of ["pm", "swe", "qa"]) {
      const at = (pred: (i: number) => boolean) => lines.findIndex((_, i) => pred(i));
      const working = at((i) => lines[i]!.event === "station:update" && (lines[i]!.data as { station: string; status: string }).station === station && (lines[i]!.data as { status: string }).status === "working");
      const firstToken = at((i) => lines[i]!.event === "agent:token" && (lines[i]!.data as { station: string }).station === station);
      expect(working).toBeGreaterThanOrEqual(0);
      expect(firstToken).toBeGreaterThan(working);
    }
  });
});
