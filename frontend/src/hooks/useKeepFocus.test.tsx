import { act, render, screen } from "@testing-library/react";
import { useRef } from "react";
import { useKeepFocus } from "./useKeepFocus";

function Box({ step }: { step: "start" | "busy" | "gone" }) {
  const ref = useRef<HTMLDivElement>(null);
  useKeepFocus(ref);
  return (
    <div ref={ref} tabIndex={-1}>
      <button>before</button>
      {step !== "gone" && <p><button disabled={step === "busy"}>send</button></p>}
      <button>after</button>
    </div>
  );
}
const settle = () => act(async () => {});
const drop = () => act(() => (document.activeElement as HTMLElement).blur()); // what a browser does by itself

it("gives the focus back to a button that was off for a while", async () => {
  const r = render(<Box step="start" />);
  act(() => screen.getByText("send").focus());
  r.rerender(<Box step="busy" />);
  drop();
  await settle();
  expect(document.body).toHaveFocus();
  r.rerender(<Box step="start" />);
  await settle();
  expect(screen.getByText("send")).toHaveFocus();
});

it("goes to what held a control that is gone, never to another control", async () => {
  const r = render(<Box step="start" />);
  act(() => screen.getByText("send").focus());
  r.rerender(<Box step="gone" />);
  await settle();
  expect(screen.getByText("before").parentElement).toHaveFocus();
});

it("leaves the focus alone after a click elsewhere", async () => {
  const r = render(<Box step="start" />);
  act(() => screen.getByText("send").focus());
  document.dispatchEvent(new Event("pointerdown"));
  drop();
  r.rerender(<Box step="gone" />);
  await settle();
  expect(document.body).toHaveFocus();
});
