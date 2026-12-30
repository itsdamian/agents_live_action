// Keyboard users keep their place inside `ref`. A pressed button is often switched off while its request is
// out, or gone afterwards; the browser then drops the focus on the page body, where Escape and Tab start over.
// Switched on again: it gets the focus back. Gone: what held it does. Never another control: a second Enter would
// press it, and it may be 刪除.

import { useEffect, type RefObject } from "react";

export function useKeepFocus(ref: RefObject<HTMLElement | null>): void {
  useEffect(() => {
    const root = ref.current;
    if (!root) return;
    let last: HTMLElement | null = null;
    let around: HTMLElement[] = []; // what holds it, inside out

    const onFocus = (e: FocusEvent) => {
      const el = e.target;
      last = null;
      if (!(el instanceof HTMLElement) || !root.contains(el) || el === root) return;
      last = el;
      around = [];
      for (let up = el.parentElement; up && root.contains(up); up = up.parentElement) around.push(up);
    };
    const onPointer = () => { last = null; }; // a click elsewhere takes the focus away on purpose
    const onChange = () => {
      if (!last || (document.activeElement && document.activeElement !== document.body)) return;
      if (last.isConnected) {
        if (!last.matches(":disabled")) last.focus({ preventScroll: true });
        return;
      }
      const holder = around.find((el) => el.isConnected) ?? root;
      if (!holder.hasAttribute("tabindex")) holder.tabIndex = -1;
      holder.focus({ preventScroll: true });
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
