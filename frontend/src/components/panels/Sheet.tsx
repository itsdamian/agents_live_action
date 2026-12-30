// A panel container (plan §11.5). Wider than 640 px it is an ordinary inline panel with a 關閉
// button. At 640 px and below it becomes a full-screen modal with a back button, locked focus and
// a locked page scroll. Escape closes it in both cases.

import { useEffect, useId, useRef, type KeyboardEvent, type ReactNode } from "react";
import { focusableIn, trapTab } from "../../hooks/useFocusTrap";
import { useKeepFocus } from "../../hooks/useKeepFocus";
import { useViewportWidth } from "../../hooks/useViewport";
import ui from "../../styles/ui.module.css";
import styles from "./Sheet.module.css";

export const SHEET_BREAKPOINT = 640;

export interface SheetProps {
  title: string;
  onClose: () => void;
  children: ReactNode;
}

/** One element tree for both forms: crossing the breakpoint (a phone being turned) must not remount
    the content, which would throw away what has been typed. */
export function Sheet({ title, onClose, children }: SheetProps) {
  const full = useViewportWidth() <= SHEET_BREAKPOINT;
  const titleId = useId();
  const ref = useRef<HTMLElement>(null);
  const openedFull = useRef(full);
  useKeepFocus(ref);

  // Focus moves in once, on open, and back to the opener on close.
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const around: HTMLElement[] = []; // what holds the opener, inside out: it may be gone by then
    for (let up = previous?.parentElement; up && up !== document.body; up = up.parentElement) around.push(up);
    (openedFull.current ? (focusableIn(el)[0] ?? el) : el).focus();
    return () => {
      if (previous?.isConnected) return previous.focus();
      const holder = around.find((up) => up.isConnected);
      if (!holder) return;
      if (!holder.hasAttribute("tabindex")) holder.tabIndex = -1; // never another control: a second Enter would press it
      holder.focus({ preventScroll: true });
    };
  }, []);

  // The page behind must not scroll while the sheet covers it.
  useEffect(() => {
    if (!full) return;
    const previous = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      document.body.style.overflow = previous;
    };
  }, [full]);

  const onKeyDown = (e: KeyboardEvent) => {
    if (e.key === "Escape") {
      e.stopPropagation();
      onClose();
    } else if (full && e.key === "Tab" && ref.current) {
      trapTab(ref.current, e);
    }
  };
  const heading = <h2 key="title" id={titleId}>{title}</h2>;
  const close = (
    <button key="close" type="button" className={ui.btn} onClick={onClose} aria-label={full ? "返回" : undefined}>
      {full ? "← 返回" : "關閉"}
    </button>
  );
  return (
    <section
      ref={ref}
      tabIndex={-1}
      className={full ? styles.full : `${ui.panel} ${styles.inline}`}
      role={full ? "dialog" : undefined}
      aria-modal={full || undefined}
      aria-labelledby={titleId}
      data-sheet={full ? "full" : "inline"}
      onKeyDown={onKeyDown}
    >
      <div className={full ? styles.fullHead : styles.head}>{full ? [close, heading] : [heading, close]}</div>
      <div className={full ? styles.fullBody : undefined}>{children}</div>
    </section>
  );
}
