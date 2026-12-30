// The shop floor. Reads the factory state and lays one Floor per pipeline inside the
// prototype's rounded `.stage` panel. The note layer (F6) is positioned against this element.
// Several lines (plan §11.5, 10.1): one floor each, stacked with their names on wide screens; on a
// phone one floor at a time, picked with tabs, a dot on a tab whose floor has something going on.

import { useCallback, useState } from "react";
import { deskMetrics } from "../../lib/layout";
import { useReducedMotion } from "../../hooks/useReducedMotion";
import { useViewportWidth } from "../../hooks/useViewport";
import { useFactoryEnv, useFactoryState } from "../../state/FactoryProvider";
import { defaultLineId } from "../../state/deskKey";
import { deskName } from "../../state/sessionAgents";
import { selectBusyFloors, selectDeskKeys, selectDeskViews, selectHiddenSubs, selectLineCounts, selectNotes, selectStats } from "../../state/selectors";
import { SHEET_BREAKPOINT, Sheet } from "../panels/Sheet";
import { RecentList, deskCardTitle } from "./DeskCard";
import { Floor } from "./Floor";
import { Note } from "./Note";
import styles from "./Stage.module.css";

export interface StageProps {
  onRemoveAgent?: (id: string, pipelineId: string) => void;
  onOpenInbox?: () => void;
  onOpenOutbox?: () => void;
  /** Desks open their recent-actions card when clicked (plan §11.7). */
  deskCards?: boolean;
}

function emptyText(state: ReturnType<typeof useFactoryState>): string {
  if (state.ready) return "還沒有座位";
  if (state.connection.status === "error") return state.connection.reason ?? "載入失敗";
  return "連線中…";
}

export function Stage({ onRemoveAgent, onOpenInbox, onOpenOutbox, deskCards = false }: StageProps) {
  const state = useFactoryState();
  const { noProjects } = useFactoryEnv();
  const width = useViewportWidth();
  const reduced = useReducedMotion();
  const stats = selectStats(state);
  const many = state.pipelines.length > 1;
  // A callback ref in state: notes mount only once the stage element exists, because a child's
  // layout effect runs before the parent's ref would be attached.
  const [stage, setStage] = useState<HTMLElement | null>(null);
  // Phone with several floors: one at a time (the default line until another tab is picked).
  const [picked, setPicked] = useState<string | null>(null);
  const tabbed = many && width <= SHEET_BREAKPOINT;
  const shown = tabbed
    ? (state.pipelines.find((p) => p.id === picked) ?? state.pipelines.find((p) => p.id === defaultLineId(state.pipelines)))?.id
    : undefined;
  const busy = selectBusyFloors(state);
  const floors = tabbed ? state.pipelines.filter((p) => p.id === shown) : state.pipelines;
  // Desk card (plan §11.7): one open at a time; a popover on wide screens, a Sheet on phones.
  const [cardDesk, setCardDesk] = useState<string | null>(null);
  const toggleCard = useCallback((id: string) => setCardDesk((cur) => (cur === id ? null : id)), []);
  const closeCard = useCallback(() => setCardDesk(null), []);
  const cardInline = width > SHEET_BREAKPOINT;
  const openCard = cardDesk && state.desks[cardDesk] ? cardDesk : null;

  return (
    <section ref={setStage} className={styles.stage} aria-label="工廠現場" data-reduced-motion={reduced || undefined}>
      {state.pipelines.length === 0 && <p className={styles.empty}>{noProjects ? "還沒有專案。按上面的「匯入專案」帶一個進來，或在 projects/ 新增一個資料夾後重新整理。" : emptyText(state)}</p>}
      {tabbed && (
        <div role="tablist" aria-label="樓層" className={styles.tabs}>
          {state.pipelines.map((p) => {
            const active = p.id === shown;
            const dot = !active && busy.has(p.id);
            return (
              <button
                key={p.id}
                type="button"
                role="tab"
                aria-selected={active}
                aria-label={dot ? `${p.name}（有動靜）` : p.name}
                className={styles.tab}
                data-floor-tab={p.id}
                onClick={() => setPicked(p.id)}
              >
                {p.name}
                {dot && <i className={styles.dot} data-testid="floor-dot" aria-hidden="true" />}
              </button>
            );
          })}
        </div>
      )}
      {floors.map((p) => {
        const views = selectDeskViews(state, p.id);
        // One line: the project's totals. Several: each line its own.
        const { done, failed } = many ? selectLineCounts(state, p.id) : { done: stats.completed, failed: stats.failed };
        return (
          <Floor
            key={p.id}
            pipelineId={p.id}
            name={many ? p.name : undefined}
            showName={many && !tabbed}
            views={views}
            metrics={deskMetrics(width, views.length)}
            queue={stats.queue}
            done={done}
            failed={failed}
            onRemoveAgent={onRemoveAgent}
            onOpenInbox={onOpenInbox}
            onOpenOutbox={onOpenOutbox}
            onToggleCard={deskCards ? toggleCard : undefined}
            cardDesk={openCard}
            cardInline={cardInline}
            hidden={selectHiddenSubs(state, p.id)}
          />
        );
      })}
      {stage && selectNotes(state)
        .filter((n) => !tabbed || n.pipelineId === shown)
        .map((n) => (
          <Note key={n.taskId} note={n} stage={stage} seatIds={selectDeskKeys(state, n.pipelineId)} />
        ))}
      {openCard && !cardInline && (
        <Sheet title={deskCardTitle(deskName(state, openCard))} onClose={closeCard}>
          <RecentList deskId={openCard} />
        </Sheet>
      )}
    </section>
  );
}
