// The speech bubble. Phase texts are typed out at the prototype's speed; the partial text lives
// in the liveText store (D12) so only this bubble re-renders while it types. With reduced motion
// the whole text appears at once.
//
// While the agent streams its answer (`agent:token`, F13) the bubble shows the last lines of that
// text instead; under reduced motion it is updated at most every 500 ms. A station that fails after
// some text keeps it, marked （中斷）; text past the cap ends with …（以下省略）.

import { useLayoutEffect } from "react";
import { useReducedMotion } from "../../hooks/useReducedMotion";
import { useThrottled } from "../../hooks/useThrottled";
import { MS_PER_CHAR, lastLines, sliceChars } from "../../lib/typewriter";
import { useFactoryEnv } from "../../state/FactoryProvider";
import { useLiveText, useTokens, type TokenView } from "../../state/liveText";
import type { DeskStateName } from "../../state/deskMachine";
import styles from "./Bubble.module.css";

export interface BubbleProps {
  deskId: string;
  state: DeskStateName;
  text: string;
  /** Type the text out (working, hello, reject, waiting); idle/cheer show it at once. */
  typed: boolean;
}

export function Bubble({ deskId, state, text, typed }: BubbleProps) {
  const { liveText } = useFactoryEnv();
  const reduced = useReducedMotion();
  const partial = useLiveText(liveText, deskId);
  const animate = typed && !reduced;

  // Layout effect: reset before paint so the previous text never flashes under the new state.
  useLayoutEffect(() => {
    if (!animate) {
      liveText.clear(deskId);
      return;
    }
    const total = Array.from(text).length;
    let count = 0;
    liveText.set(deskId, "");
    if (total === 0) return;
    const id = setInterval(() => {
      count += 1;
      liveText.set(deskId, sliceChars(text, count));
      if (count >= total) clearInterval(id);
    }, MS_PER_CHAR);
    return () => {
      clearInterval(id);
      liveText.clear(deskId);
    };
  }, [animate, text, deskId, liveText]);

  const tokens = useTokens(liveText, deskId);
  const streamed = useThrottled(streamedText(tokens, state), reduced ? REDUCED_TOKEN_MS : 0);
  if (streamed !== null) {
    // The streaming text is decoration; a screen reader gets the phase text.
    return (
      <div className={styles.bubble} data-state={state} data-tokens={tokens?.interrupted ? "interrupted" : "streaming"}>
        <span className={styles.stream} aria-hidden>
          <span className={styles.streamText} data-bubble-text>{keepMarkWhole(streamed)}</span>
        </span>
        <span className={styles.srOnly}>{tokens?.interrupted ? `${text}（中斷）` : text}</span>
      </div>
    );
  }

  const shown = lastLines(animate ? partial : text);
  const typing = animate && shown !== text;
  return (
    <div className={styles.bubble} data-state={state}>
      <span className={styles.text} data-bubble-text aria-hidden={typing || undefined}>{shown}</span>
      {typing && <span className={styles.srOnly}>{text}</span>}
    </div>
  );
}

/** The mark at the end of a streamed text never breaks across lines (a narrow bubble split it). */
function keepMarkWhole(text: string) {
  const mark = [INTERRUPTED_MARK, "（以下省略）"].find((m) => text.endsWith(m));
  if (!mark) return text;
  return (
    <>
      {text.slice(0, -mark.length)}
      <span className={styles.mark}>{mark}</span>
    </>
  );
}

/** Under reduced motion the token text is replaced at most this often (plan §11.5). */
export const REDUCED_TOKEN_MS = 500;
export const INTERRUPTED_MARK = "（中斷）";
export const TRUNCATED_MARK = "…（以下省略）";

/**
 * The bubble text while a desk streams (or failed mid-stream), or null to show the phase text.
 * Blank lines are left out: they would push the text itself out of a three-line bubble.
 */
function streamedText(tokens: TokenView | null, state: DeskStateName): string | null {
  if (!tokens || tokens.text.trim() === "") return null;
  if (!tokens.interrupted && state !== "working") return null;
  const suffix = tokens.interrupted ? INTERRUPTED_MARK : tokens.truncated ? TRUNCATED_MARK : "";
  const lines = tokens.text.split("\n").filter((line) => line.trim() !== "");
  return lastLines(lines.join("\n").trimEnd() + suffix);
}
