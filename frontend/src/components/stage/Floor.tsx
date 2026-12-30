// One pipeline = one floor: inbox tray, the desks in seat order, outbox tray.
// Metrics (desk width etc.) arrive as CSS custom properties.

import { useRef } from "react";
import { useKeepFocus } from "../../hooks/useKeepFocus";
import type { CSSProperties } from "react";
import { metricsStyle, type DeskMetrics } from "../../lib/layout";
import type { DeskView } from "../../state/selectors";
import { Desk } from "./Desk";
import { SessionMeter } from "./SessionMeter";
import styles from "./Floor.module.css";
import { Tray } from "./Tray";

export interface FloorProps {
  pipelineId: string;
  /** The floor's accessible name when several floors exist. */
  name?: string;
  /** Also show the name as a heading above the desks (several floors on a wide screen). */
  showName?: boolean;
  views: DeskView[];
  metrics: DeskMetrics;
  queue: number;
  done: number;
  failed: number;
  onRemoveAgent?: (id: string, pipelineId: string) => void;
  onOpenInbox?: () => void;
  onOpenOutbox?: () => void;
  onToggleCard?: (id: string) => void;
  /** Desk whose recent-actions card is open. */
  cardDesk?: string | null;
  cardInline?: boolean;
  /** Subagents at work beyond the desks that fit. */
  hidden?: number;
}

export function Floor({ pipelineId, name, showName = false, views, metrics, queue, done, failed, onRemoveAgent, onOpenInbox, onOpenOutbox, onToggleCard, cardDesk = null, cardInline = true, hidden = 0 }: FloorProps) {
  const lead = views.find((v) => v.lead);
  const ref = useRef<HTMLDivElement>(null);
  useKeepFocus(ref);
  return (
    <div
      ref={ref}
      className={styles.floor}
      data-floor={pipelineId}
      data-compact={metrics.compact || undefined}
      style={metricsStyle(metrics) as CSSProperties}
      role="group"
      aria-label={name}
    >
      {showName && name && <h3 className={styles.name}>{name}</h3>}
      {lead?.lead?.running && <SessionMeter running={lead.lead.running} waiting={lead.gate !== null} />}
      <Tray kind="inbox" count={queue} onOpen={onOpenInbox} />
      {views.map((v) => (
        <Desk key={v.id} view={v} onRemove={onRemoveAgent} compact={metrics.compact} onToggleCard={onToggleCard} cardOpen={cardDesk === v.id} cardInline={cardInline} />
      ))}
      {hidden > 0 && <p className={styles.more} role="status">還有 {hidden} 人</p>}
      <Tray kind="outbox" count={done} failed={failed} onOpen={onOpenOutbox} />
    </div>
  );
}
