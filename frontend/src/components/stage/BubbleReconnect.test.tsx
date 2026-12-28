import { act, render, screen } from "@testing-library/react";
import { vi } from "vitest";
import { StaticFactoryProvider } from "../../state/FactoryProvider";
import { createLiveText } from "../../state/liveText";
import { ready } from "../../test/factories";
import { Bubble } from "./Bubble";

afterEach(() => vi.useRealTimers());

it("a snapshot with the same phase text does not leave the bubble empty", () => {
  vi.useFakeTimers();
  const liveText = createLiveText();
  render(
    <StaticFactoryProvider state={ready()} env={{ liveText }}>
      <Bubble deskId="runner" state="working" text="執行 `sleep 8`（1/1）" typed />
    </StaticFactoryProvider>,
  );
  act(() => vi.advanceTimersByTime(5000));
  liveText.applyToken({ task_id: "t", station: "pm", attempt: 1, seq: 1, kind: "text", text: "x", final: false, truncated: false } as never);
  act(() => liveText.clearTokens()); // what FactoryProvider does on every snapshot
  expect(screen.getByText("執行 `sleep 8`（1/1）")).toBeInTheDocument();
  expect(liveText.tokens("pm")).toBeNull();
});
