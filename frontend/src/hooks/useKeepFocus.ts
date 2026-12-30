// Keyboard users keep their place inside `ref`. A pressed button is often switched off while its request is
// out, or gone afterwards; the browser then drops the focus on the page body, where Escape and Tab start over.
// Switched on again: it gets the focus back. Gone: the control before it does (never the one after it, so a
// second Enter can not press something else that matters).

import { useEffect, type RefObject } from "react";
import { focusableIn } from "./useFocusTrap";

export function useKeepFocus(ref: RefObject<HTMLElement | null>): void {
  useEffect(() => {
    const root = ref.current;
    if (!root) return;
    let last: HTMLElement | null = null;
    let around: { el: HTMLElement; place: number }[] = []; // what holds it, inside out, and its place there

    const onFocus = (e: FocusEvent) => {
      const el = e.target;
      last = null;
      if (!(el instanceof HTMLElement) || !root.contains(el) || el === root) return;
      last = el;
      around = [];
      for (let up = el.parentElement; up && root.contains(up); up = up.parentElement) {
        around.push({ el: up, place: focusableIn(up).indexOf(el) });
      }
    };
    const onPointer = () => { last = null; }; // a click elsewhere takes the focus away on purpose
    const onChange = () => {
      if (!last || (document.activeElement && document.activeElement !== document.body)) return;
      if (last.isConnected) {
        if (!last.matches(":disabled")) last.focus({ preventScroll: true });
        return;
      }
      for (const { el, place } of around) {
        if (!el.isConnected) continue;
        const items = focusableIn(el);
        if (items.length === 0) continue;
        items[Math.min(Math.max(0, place - 1), items.length - 1)]!.focus({ preventScroll: true });
        return;
      }
      root.focus({ preventScroll: true });
    };

    document.addEventListener("focusin", onFocus);
    document.addEventListener("pointerdown", onPointer);
    const watch = new MutationObserver(onChange);
    watch.observe(root, { childList: true, subtree: true, attributes: true, attributeFilter: ["disabled"] });
    return () => {
      document.removeEventListener("focusin", onFocus);
      document.removeEventListener("pointerdown", onPointer);
      watch.disconnect();
    };
  }, [ref]);
}
