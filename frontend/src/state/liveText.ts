// High-frequency text (token stream, typewriter progress) lives outside the reducer (D12):
// each desk subscribes to its own station with useSyncExternalStore, so a token arriving for
// one desk does not re-render the whole tree.

import { useSyncExternalStore } from "react";
import type { AgentTokenData } from "../types/events";

type Listener = () => void;

/** What a desk has streamed so far (`agent:token`, plan D16; F13). Replaced, never mutated. */
export interface TokenView {
  taskId: string;
  attempt: number;
  seq: number;
  /** The text since the attempt began or the last reset. */
  text: string;
  /** The final event has arrived. */
  final: boolean;
  /** The final event says text past the cap was dropped. */
  truncated: boolean;
  /** The station failed after this text (refusal, truncation, error): the HUD marks it 中斷. */
  interrupted: boolean;
}

export interface LiveTextStore {
  /** Current typewriter text of a desk ("" when none). The string is stable between changes. */
  get(stationId: string): string;
  set(stationId: string, text: string): void;
  append(stationId: string, text: string): void;
  /**
   * Apply an `agent:token` event to its desk's token text (kept apart from the typewriter's): a
   * new `attempt` or a `reset` starts it over; a duplicate or late `seq` is dropped.
   */
  applyToken(token: AgentTokenData): void;
  /** The desk's token text, or null. The object is stable between changes. */
  tokens(stationId: string): TokenView | null;
  /**
   * The station failed on `taskId` (default: the task of the text shown): keep its token text,
   * marked interrupted. Sticky for that visit: the failure is sent before the seat's last tokens,
   * so text of that task arriving afterwards stays marked too, until the next `startTokens`.
   */
  interruptTokens(stationId: string, taskId?: string): void;
  /**
   * A station starts working on `taskId`: drop token text left from another task or a finished
   * visit (text of this very visit, which can arrive first on the live channel, is kept).
   */
  startTokens(stationId: string, taskId: string): void;
  clear(stationId: string): void;
  clearAll(): void;
  /** Every desk's token text (a snapshot starts it over). The typewriter's text stays: its bubble
      types only when the text changes, so clearing it would leave the bubble empty. */
  clearTokens(): void;
  subscribe(listener: Listener): () => void;
}

export function createLiveText(): LiveTextStore {
  const texts = new Map<string, string>();
  const tokenViews = new Map<string, TokenView>();
  // Desk → the task whose current visit failed (QA gate E F1: tokens can land after the error).
  const failed = new Map<string, string>();
  const listeners = new Set<Listener>();
  const emit = () => listeners.forEach((l) => l());

  const write = (id: string, text: string) => {
    if ((texts.get(id) ?? "") === text) return;
    if (text === "") texts.delete(id);
    else texts.set(id, text);
    emit();
  };

  return {
    get: (id) => texts.get(id) ?? "",
    set: (id, text) => write(id, text),
    append: (id, text) => write(id, (texts.get(id) ?? "") + text),
    applyToken: (t) => {
      const m = tokenViews.get(t.station);
      const sameRun = m !== undefined && m.taskId === t.task_id && m.attempt === t.attempt;
      if (sameRun && t.seq <= m.seq) return; // duplicate or late
      const restart = !sameRun || t.reset === true;
      tokenViews.set(t.station, {
        taskId: t.task_id,
        attempt: t.attempt,
        seq: t.seq,
        text: (restart ? "" : m.text) + t.text,
        final: t.final,
        truncated: t.final && t.truncated,
        interrupted: failed.get(t.station) === t.task_id,
      });
      emit();
    },
    tokens: (id) => tokenViews.get(id) ?? null,
    interruptTokens: (id, taskId) => {
      const m = tokenViews.get(id);
      const task = taskId ?? m?.taskId;
      if (task === undefined) return;
      failed.set(id, task);
      if (!m || m.taskId !== task || m.text === "" || m.interrupted) return;
      tokenViews.set(id, { ...m, interrupted: true });
      emit();
    },
    startTokens: (id, taskId) => {
      failed.delete(id); // a new visit: whatever failed before is over
      const m = tokenViews.get(id);
      if (!m || (m.taskId === taskId && !m.final && !m.interrupted)) return;
      tokenViews.delete(id);
      emit();
    },
    clear: (id) => write(id, ""),
    clearAll: () => {
      if (texts.size === 0 && tokenViews.size === 0) {
        failed.clear();
        return;
      }
      failed.clear();
      texts.clear();
      tokenViews.clear();
      emit();
    },
    clearTokens: () => {
      failed.clear();
      if (tokenViews.size === 0) return;
      tokenViews.clear();
      emit();
    },
    subscribe: (l) => {
      listeners.add(l);
      return () => {
        listeners.delete(l);
      };
    },
  };
}

/** Subscribe one component to one station's live text. */
export function useLiveText(store: LiveTextStore, stationId: string): string {
  return useSyncExternalStore(store.subscribe, () => store.get(stationId), () => "");
}

/** Subscribe one component to one desk's token text. */
export function useTokens(store: LiveTextStore, stationId: string): TokenView | null {
  return useSyncExternalStore(store.subscribe, () => store.tokens(stationId), () => null);
}
