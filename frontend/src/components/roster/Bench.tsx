// The bench: agents that exist but sit in no lineup. They can take their seat again ("回座",
// at the end of the line; with several lines, of the line picked here) or, if custom, be deleted
// for good (after an inline confirmation).

import { useState } from "react";
import { useLineup } from "../../hooks/useLineup";
import { NO_SEAT_LINE, seatLine } from "../../lib/sessionLine";
import { modelBadge, selectBench } from "../../state/selectors";
import { LIMITS } from "../../lib/validation";
import { useFactoryState } from "../../state/FactoryProvider";
import ui from "../../styles/ui.module.css";
import styles from "./Bench.module.css";

export function Bench() {
  const state = useFactoryState();
  const lineup = useLineup();
  const [confirming, setConfirming] = useState<string | null>(null);
  const [picked, setPicked] = useState<string | null>(null);
  const bench = selectBench(state);
  if (bench.length === 0) return null;
  const many = state.pipelines.length > 1;
  const { lines, line } = seatLine(state.pipelines, picked, lineup.defaultLine);
  const full = line === null || lineup.seatsOf(line).length >= LIMITS.seatsPerLine;

  return (
    <section className={`${ui.panel} ${styles.bench}`} aria-label="板凳">
      <h2>板凳</h2>
      <p className={ui.hint}>還沒入座的同事。</p>
      {many && (
        <label className={styles.line}>
          <span>回座到</span>
          <select className={ui.input} value={line ?? ""} onChange={(e) => setPicked(e.target.value)}>
            {lines.map((p) => (
              <option key={p.id} value={p.id}>{p.name}</option>
            ))}
          </select>
        </label>
      )}
      <ul className={styles.list}>
        {bench.map((a) => {
          const badge = modelBadge(a.effective_llm);
          return (
            <li key={a.id} className={styles.item} data-agent={a.id}>
              <span className={styles.name}>
                <b>{a.display_name}</b>
                <span className={styles.badge} data-model={badge.label}>{badge.label}</span>
              </span>
              <span className={styles.duty}>{a.duty}</span>
              <span className={styles.buttons}>
                <button type="button" className={`${ui.btn} ${ui.small}`} disabled={lineup.busy || full} title={line === null ? NO_SEAT_LINE : full ? `這條線已經有 ${LIMITS.seatsPerLine} 席` : undefined} onClick={() => line !== null && void lineup.seatBack(a.id, line)}>
                  回座
                </button>
                {!a.builtin &&
                  (confirming === a.id ? (
                    <>
                      <button type="button" className={`${ui.btn} ${ui.small} ${ui.danger}`} disabled={lineup.busy} onClick={() => { setConfirming(null); void lineup.deleteAgent(a.id); }}>
                        確定刪除
                      </button>
                      <button type="button" className={`${ui.btn} ${ui.small}`} onClick={() => setConfirming(null)}>
                        不刪了
                      </button>
                    </>
                  ) : (
                    <button type="button" className={`${ui.btn} ${ui.small} ${ui.danger}`} aria-label={`刪除 ${a.display_name}`} onClick={() => setConfirming(a.id)}>
                      刪除
                    </button>
                  ))}
              </span>
            </li>
          );
        })}
      </ul>
    </section>
  );
}
