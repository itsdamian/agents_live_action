"""A session without Claude, Docker or a network (plan S13).

It prints what the real CLI prints, so everything after it is the real code. The title of the task
chooses what happens. The money is pretend: it is shown for the session, but no budget is charged.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator

from core.session.export import Export
from core.session.space import Account, Check, TurnEnd, TurnSpec, Use
from core.stores import SessionRecord
from models.task import Task

SCENARIOS = ("solo", "team", "fix", "cap", "error")
_PARTS = (("後端", "src/api.py"), ("前端", "src/page.tsx"), ("測試", "tests/test_api.py"))


def scenario_of(title: str) -> str:
    return next((s for s in SCENARIOS if f"[{s}]" in title.lower()), "team")


def _assistant(block: dict, agent: str | None = None) -> dict:
    message = {"role": "assistant", "content": [block]}
    return {"type": "assistant", "message": message, **({"agent_id": agent} if agent else {})}


def _text(text: str, agent: str | None = None) -> dict:
    return _assistant({"type": "text", "text": text}, agent)


def _tool(name: str, agent: str | None = None, **given: str) -> dict:
    return _assistant({"type": "tool_use", "name": name, "input": given}, agent)


def _result(text: str, ok: bool = True) -> dict:
    return {"type": "result", "subtype": "success" if ok else "error_during_execution", "is_error": not ok, "result": text}


def _use(cost: float) -> Use:
    return Use(int(cost * 200_000), int(cost * 20_000), cost)


class FakeSession:
    """``pace`` is the time between two events in seconds."""

    def __init__(self, task: Task, record: SessionRecord, *, pace: float = 0.6) -> None:
        self._task_id, self._scenario = task.id, scenario_of(task.title)
        self._max_total = record.settings["max_total"]
        self._budget = record.budget_usd
        self._model = record.settings["model"]
        self._pace = pace
        self._turns: dict[int, list[bytes]] = {}
        self._costs: dict[int, float] = {}
        self._shares: dict[str, float] = {}  # what each subagent cost, of the first turn
        self._stopped = asyncio.Event()

    commands: list[list[str]] = []
    exclude: list[str] = []

    async def open(self, files: dict[str, bytes]) -> None:
        pass

    async def result(self, base: dict[str, bytes]) -> Export:
        text = f"# 示範\n\n這是 Mock session 為任務 {self._task_id} 提出的示範檔案，不是模型寫的。\n"
        return Export(files=base | {f"mock-demo/{self._task_id}.md": text.encode()})

    async def start(self, n: int, spec: TurnSpec) -> None:
        self._turns[n] = [json.dumps(e, ensure_ascii=False).encode() + b"\n" for e in self._events(n)]
        self._costs[n] = 0.0

    def _events(self, n: int) -> list[dict]:
        read = _tool("Read", file_path="/work/src/CLAUDE.md")
        test = _tool("Bash", command="（示範）執行專案測試", description="執行測試")
        if n > 1:
            return [_text("先看哪裡不對，再修正。"), _tool("Edit", file_path="/work/src/src/api.py"), test, _result("已修正，測試通過。")]
        if self._scenario == "cap":
            return [read, _text("這張任務不小，我先自己做第一部分。"), _tool("Write", file_path="/work/src/src/api.py"),
                    _result("API Error: 403 the budget of this task is used up", ok=False)]
        if self._scenario == "error":
            return [read, _tool("Bash", command="make build")]
        parts = _PARTS[: self._max_total] if self._scenario == "team" else ()
        if not parts:
            return [read, _text("這張任務不大，我自己完成。"), _tool("Write", file_path="/work/src/src/api.py"), test,
                    _result("完成。改了一個檔案，測試通過。")]
        found = [read, _text(f"分成 {len(parts)} 部分，同時交給 {len(parts)} 位：{'、'.join(p for p, _ in parts)}。")]
        for i, (part, _) in enumerate(parts, 1):
            found.append({"type": "system", "subtype": "task_started", "task_id": f"fake-{i}", "task_type": "local_agent",
                          "subagent_type": "general-purpose", "description": f"寫{part}"})
        found += [_tool("Bash", f"fake-{i}", command="pytest -q tests") if part == "測試" else
                  _tool("Read", f"fake-{i}", file_path="/work/src/README.md") for i, (part, _) in enumerate(parts, 1)]
        found += [_tool("Write", f"fake-{i}", file_path=f"/work/src/{path}") for i, (_, path) in enumerate(parts, 1)]
        for i, (part, _) in enumerate(parts, 1):
            found.append({"type": "system", "subtype": "task_notification", "task_id": f"fake-{i}", "status": "completed",
                          "summary": f"{part}完成"})
        return [*found, _text("檢查各部分的成果並合併。"), test, _result("完成。三個部分已合併，測試通過。")]

    async def output(self, n: int, offset: int) -> AsyncIterator[bytes]:
        lines, at = self._turns[n], 0
        for i, line in enumerate(lines, 1):
            if at >= offset:
                try:
                    await asyncio.wait_for(self._stopped.wait(), self._pace)
                    return
                except TimeoutError:
                    pass
                self._costs[n] = (self._budget if self._scenario == "cap" else 0.02 * len(lines)) * i / len(lines)
                if n == 1 and (parts := sum(b'"task_started"' in x for x in lines[:i])):
                    share = round(self._costs[1] / (parts + 1), 6)
                    self._shares = {f"fake-{k}": share for k in range(1, parts + 1)}
                yield line
            at += len(line)

    async def has(self, n: int) -> bool:
        return n in self._turns

    async def halt(self) -> None:
        self._stopped.set()

    async def end_of(self, n: int) -> TurnEnd:
        if self._stopped.is_set():
            return TurnEnd(143)
        if self._scenario == "error":
            return TurnEnd(1, stderr="（示範）Claude Code 意外結束")
        return TurnEnd(1 if self._scenario == "cap" else 0)

    async def account(self) -> Account:
        cost = round(sum(self._costs.values()), 6)
        agents = {"": cost - sum(self._shares.values())} | self._shares
        return Account(cost, 0, {self._model: _use(cost)} if cost else {}, {a: _use(c) for a, c in agents.items()} if cost else {},
                       provider="mock")

    async def limit(self, budget_usd: float) -> None:
        self._budget = budget_usd

    async def check(self, n: int, files: dict[str, bytes]) -> Check:
        if self._scenario == "fix" and n == 1:
            return Check(False, "（示範）tests/test_api.py：預期 200，實際 500", "（示範）1 個測試失敗")
        return Check(True, report="（示範）全部通過")

    async def notes(self) -> bytes | None:
        note = {"action": "add", "text": "（示範）這條筆記由 Mock session 提出，核准後之後的任務都會讀到"}
        return json.dumps([note]).encode() if self._scenario == "team" else None

    async def close(self) -> None:
        self._stopped.set()
