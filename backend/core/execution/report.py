"""Execution report: the full markdown, the shorter text handed to QA and the rework feedback
(execution-station plan E9/E10, spec R2/R9)."""

from __future__ import annotations

from dataclasses import dataclass, field

QA_REPORT_LIMIT = 16 * 1024
FEEDBACK_OUTPUT_LIMIT = 1500
FEEDBACK_LIMIT = 6000

FORMAT_HELP = (
    "沒有解析到任何可放進沙盒的檔案。請把每個檔案放在帶 `path=` 的程式碼區塊裡，例如：\n"
    "```go path=core/hello.go\npackage core\n```\n"
    "路徑必須是專案內的相對路徑（不可用絕對路徑、`..`、`.env`、`.git`、`agents/`、`deliverables/`、`logs/`）。"
    "可另用 ```run-commands 區塊（JSON 陣列的 argv）建議額外指令。"
)


@dataclass
class CommandRun:
    argv: list[str]
    required: bool = True
    suggested: bool = False
    exit_code: int | None = None
    duration_ms: int = 0
    timed_out: bool = False
    truncated: bool = False
    fail_on_output: bool = False
    skipped_reason: str | None = None
    output: str = ""

    @property
    def skipped(self) -> bool:
        return self.skipped_reason is not None

    @property
    def ok(self) -> bool:
        if self.skipped or self.timed_out or self.exit_code != 0:
            return False
        return not (self.fail_on_output and self.output.strip())

    @property
    def cmdline(self) -> str:
        return " ".join(self.argv)

    def status(self) -> str:
        if self.skipped:
            return f"未執行（{self.skipped_reason}）"
        if self.timed_out:
            return "逾時"
        if self.exit_code != 0:
            return f"失敗（結束碼 {self.exit_code}）"
        if self.fail_on_output and self.output.strip():
            return "失敗（結束碼 0 但有輸出）"
        return "通過"

    def public(self) -> dict:
        """Event/DB shape: everything but the output text."""
        return {
            "argv": list(self.argv), "required": self.required, "suggested": self.suggested,
            "exit_code": self.exit_code, "duration_ms": self.duration_ms, "timed_out": self.timed_out,
            "truncated": self.truncated, "skipped_reason": self.skipped_reason, "ok": self.ok,
        }


@dataclass
class ExecutionOutcome:
    passed: bool
    image: str
    files: int = 0
    rejected: list[tuple[str, str]] = field(default_factory=list)
    commands: list[CommandRun] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    empty_manifest: bool = False
    total_ms: int = 0


def _clip(text: str, limit: int) -> str:
    """Keep the head (2/3) and the tail (1/3) of ``text`` when it is longer than ``limit``."""

    if len(text) <= limit:
        return text
    head = limit * 2 // 3
    tail = limit - head
    return f"{text[:head]}\n…（中間 {len(text) - limit} 字已省略）…\n{text[-tail:]}"


def _summary(o: ExecutionOutcome) -> str:
    lines = [
        "# 執行報告",
        "",
        f"- 結果：{'通過' if o.passed else '未通過'}",
        f"- 映像檔：`{o.image}`",
        f"- 放進沙盒的檔案數：{o.files}",
        f"- 總耗時：{o.total_ms / 1000:.1f} 秒",
    ]
    if o.rejected:
        lines += ["", "## 被拒絕的檔案", ""] + [f"- `{p}`：{why}" for p, why in o.rejected]
    for n in o.notes:
        lines.append(f"- 注意：{n}")
    if o.empty_manifest:
        lines += ["", "## 檔案清單格式", "", FORMAT_HELP]
    if o.commands:
        lines += ["", "## 指令結果", "", "| 指令 | 類型 | 結果 | 耗時 |", "|---|---|---|---|"]
        for c in o.commands:
            kind = "建議" if c.suggested else ("必要" if c.required else "選用")
            lines.append(f"| `{c.cmdline}` | {kind} | {c.status()} | {c.duration_ms / 1000:.1f}s |")
    return "\n".join(lines)


def _details(o: ExecutionOutcome, per_command: int | None) -> str:
    parts: list[str] = []
    for c in o.commands:
        if c.skipped or not c.output.strip():
            continue
        out = c.output if per_command is None else _clip(c.output, per_command)
        flag = "（輸出過長，已被 runner 截斷）" if c.truncated else ""
        parts.append(f"### `{c.cmdline}` — {c.status()}{flag}\n\n```\n{out.rstrip()}\n```")
    return ("\n\n## 指令輸出\n\n" + "\n\n".join(parts)) if parts else ""


def full_report(o: ExecutionOutcome) -> str:
    """The deliverable: nothing left out (runner output is already capped at 1 MB per command)."""

    return _summary(o) + _details(o, None) + "\n"


def qa_report(o: ExecutionOutcome, limit: int = QA_REPORT_LIMIT) -> str:
    """The text QA sees: the whole summary, outputs shortened to fit ``limit`` characters."""

    full = full_report(o)
    if len(full) <= limit:
        return full
    summary = _summary(o)
    with_out = [c for c in o.commands if not c.skipped and c.output.strip()]
    budget = max(400, (limit - len(summary) - 200) // max(1, len(with_out)) - 120)
    text = summary + _details(o, budget) + "\n"
    if len(text) > limit:
        text = text[: limit - 60] + "\n（報告過長，其餘內容請看完整執行報告）\n"
    else:
        text += "（輸出已縮短；完整內容請看完整執行報告）\n"
    return text


def rework_feedback(o: ExecutionOutcome) -> str:
    """The rejection note for the make station in front of the run seat."""

    if o.empty_manifest:
        return "沙盒執行沒有開始：" + FORMAT_HELP
    lines = ["沙盒執行未通過，請依下列結果修正："]
    for c in o.commands:
        if c.required and not c.ok:
            lines.append(f"\n指令 `{c.cmdline}` {c.status()}")
            if c.output.strip():
                lines.append("```\n" + _clip(c.output.strip(), FEEDBACK_OUTPUT_LIMIT) + "\n```")
    if o.rejected:
        lines.append("\n被拒絕的檔案：" + "；".join(f"`{p}`（{why}）" for p, why in o.rejected))
    text = "\n".join(lines)
    return text if len(text) <= FEEDBACK_LIMIT else text[:FEEDBACK_LIMIT] + "\n（以下省略）"
