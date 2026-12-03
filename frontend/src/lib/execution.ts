// How an execution pass (one `run:executed`, one `task_run_executions` row) reads on screen.

import type { RunCommandSummary } from "../types/events";

/** `go build ./...` — the command as one line (display only; the sandbox gets the argv itself). */
export function commandLine(c: Pick<RunCommandSummary, "argv">): string {
  return c.argv.join(" ");
}

export type CommandVerdict = "pass" | "fail" | "skipped";

export function commandVerdict(c: RunCommandSummary): CommandVerdict {
  if (c.skipped_reason !== null) return "skipped";
  return c.ok ? "pass" : "fail";
}

/** The status text of a command, the same wording as the report the QA seat reads. */
export function commandStatus(c: RunCommandSummary): string {
  if (c.skipped_reason !== null) return `未執行（${c.skipped_reason}）`;
  if (c.timed_out) return "逾時";
  if (c.exit_code !== 0) return `失敗（結束碼 ${c.exit_code ?? "?"}）`;
  return c.ok ? "通過" : "失敗（結束碼 0 但有輸出）";
}

export function durationText(ms: number): string {
  return ms < 100 ? `${ms} 毫秒` : `${(ms / 1000).toFixed(1)} 秒`;
}
