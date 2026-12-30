// One desk: bubble, character, name plate with model badge, status line, and the `spot`
// where notes land (the note layer measures it via data-spot).

import { agentColor } from "../../lib/colors";
import { bubbleText, mockHint, statusText } from "../../lib/bubble";
import { modelBadge, type DeskView } from "../../state/selectors";
import { Avatar } from "./Avatar";
import { Bubble } from "./Bubble";
import { DeskCard } from "./DeskCard";
import { GateControls } from "./GateControls";
import styles from "./Desk.module.css";

export interface DeskProps {
  view: DeskView;
  /** Shows the "×" on the name plate: takes the seat off this desk's line (`PUT /pipelines/{id}`, F16b). */
  onRemove?: (id: string, pipelineId: string) => void;
  /** Compact floors (many seats / narrow screens) overlay the badge on the name plate. */
  compact?: boolean;
  /** Clicking the desk (the character at it) toggles the recent-actions card (plan §11.7). */
  onToggleCard?: (id: string) => void;
  /** The card is open for this desk. */
  cardOpen?: boolean;
  /** Draw the card as a popover under the desk (wide screens); false when Stage shows a Sheet. */
  cardInline?: boolean;
}

/** States whose bubble text is typed out like the prototype's `say()`. */
const TYPED_STATES: ReadonlySet<string> = new Set(["working", "hello", "reject", "waiting"]);

function ModelBadge({ view }: { view: DeskView }) {
  const llm = view.agent?.effective_llm;
  if (!llm || view.sub) return null; // which model a subagent has is not known
  const badge = modelBadge(llm);
  const sandbox = llm.provider === "sandbox";
  const title = badge.hint ? mockHint(badge.hint) : sandbox ? `在沙盒裡執行（映像檔 ${llm.model}）` : llm.model;
  return (
    <span
      className={styles.badge}
      data-model={badge.label}
      data-hint={badge.hint ?? undefined}
      title={title}
      aria-label={sandbox ? `執行環境：${badge.label}（${llm.model}）` : `模型：${badge.label}${badge.hint ? `（${mockHint(badge.hint)}）` : ""}`}
    >
      {badge.label}
    </span>
  );
}

export function Desk({ view, onRemove, compact = false, onToggleCard, cardOpen = false, cardInline = true }: DeskProps) {
  const { desk, agent } = view;
  const name = agent?.display_name ?? view.seat;
  const status = statusText(view);
  const cls = [styles.desk, desk.state === "hello" ? styles.enter : "", desk.state === "leaving" ? styles.leave : ""]
    .filter(Boolean)
    .join(" ");

  return (
    <div className={cls} data-desk={view.id} data-state={desk.state} data-sub={view.sub} data-lead={view.lead ? true : undefined} data-compact={compact || undefined} data-pending-exit={desk.pendingExit || undefined} role="group" aria-label={`${name}：${status}`}>
      <Bubble deskId={view.id} state={desk.state} text={bubbleText(view)} typed={TYPED_STATES.has(desk.state)} />
      <div className={styles.tail} />
      {view.gate && <GateControls gate={view.gate} />}
      {onToggleCard ? (
        <button
          type="button"
          className={styles.deskBtn}
          aria-label={`看 ${name} 最近的動作`}
          aria-expanded={cardOpen}
          aria-controls={cardOpen && cardInline ? `desk-card-${view.id}` : undefined}
          aria-haspopup="dialog"
          data-desk-button={view.id}
          onClick={() => onToggleCard(view.id)}
        >
          <Avatar look={agent?.look ?? "cap"} color={agentColor(view.seat)} state={desk.state} />
        </button>
      ) : (
        <Avatar look={agent?.look ?? "cap"} color={agentColor(view.seat)} state={desk.state} />
      )}
      <div className={styles.plate}>
        <b>{name}</b>
        <ModelBadge view={view} />
        {onRemove && !view.sub && !view.lead && (
          <button type="button" className={styles.x} aria-label={`請 ${name} 離開`} onClick={() => onRemove(view.seat, view.pipelineId)}>
            <span aria-hidden="true">×</span>
          </button>
        )}
      </div>
      <div className={styles.status}>{status}</div>
      <span className={styles.spot} data-spot={view.id} />
      {cardOpen && cardInline && onToggleCard && <DeskCard deskId={view.id} name={name} onClose={() => onToggleCard(view.id)} />}
    </div>
  );
}
