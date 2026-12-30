"""Reads what Claude Code prints (``--output-format stream-json``), plan S7 and S12.

The output comes from inside the container, where the project's own programs run too: it is good for
showing what happens, never for deciding anything (tests, changes and cost have other sources). Events
this version does not know are skipped. ``backend/tests/fixtures/session`` holds recorded outputs.
"""

from __future__ import annotations

import json
from dataclasses import dataclass

from core.session.secrets import hide

ACTION_MAX = 120
NAME_MAX = 60
TEXT_MAX = 4000
COMMAND_MAX = 500
HIDE_MAX = 20_000  # characters looked at; what is shown is far shorter
MAX_LINE = 8 * 1024 * 1024
WORKDIR = "/work/src/"

# The one input of a tool that says best what it is doing.
_ACTION_INPUTS = ("file_path", "notebook_path", "command", "pattern", "description", "path", "query", "skill")


@dataclass(frozen=True)
class SessionEvent:
    """``kind``: ``started`` / ``ended`` (a subagent), ``action`` (a tool call), ``text``, ``result``.

    ``agent`` is the subagent's id, ``None`` for the lead. ``name`` and ``role`` belong to ``started``;
    ``ok`` to ``ended`` and ``result``, whose ``name`` is the CLI's word for how it ended. ``command`` is what an
    ``action`` runs in the shell, if it does.
    """

    kind: str
    agent: str | None = None
    text: str = ""
    name: str = ""
    role: str = ""
    ok: bool = True
    command: str = ""


def _clean(value: object, limit: int, *, one_line: bool = True) -> str:
    text = hide(value[:HIDE_MAX] if isinstance(value, str) else "")
    text = "".join(c for c in text if c.isprintable() or c in "\n\t")
    if one_line:
        text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _action(tool: dict) -> str:
    given = tool.get("input") if isinstance(tool.get("input"), dict) else {}
    detail = next((given[k] for k in _ACTION_INPUTS if isinstance(given.get(k), str) and given[k].strip()), "")
    return _clean(f"{tool.get('name')} {detail.replace(WORKDIR, '')}".strip(), ACTION_MAX)


def _command(tool: dict) -> str:
    given = tool.get("input")
    if tool.get("name") != "Bash" or not isinstance(given, dict):
        return ""
    return _clean(given.get("command"), COMMAND_MAX, one_line=False).strip()


def parse(line: bytes | str) -> list[SessionEvent]:
    try:
        event = json.loads(line)
    except ValueError:
        return []
    if not isinstance(event, dict):
        return []
    kind = event.get("type")
    if kind == "assistant":
        agent = event.get("agent_id") if isinstance(event.get("agent_id"), str) else None
        message = event.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        found = []
        for block in content if isinstance(content, list) else ():
            if not isinstance(block, dict):
                continue
            if block.get("type") == "text" and (text := _clean(block.get("text"), TEXT_MAX, one_line=False).strip()):
                found.append(SessionEvent("text", agent, text))
            elif block.get("type") == "tool_use" and isinstance(block.get("name"), str):
                found.append(SessionEvent("action", agent, _action(block), command=_command(block)))
        return found
    if kind == "result":
        return [SessionEvent("result", name=_clean(event.get("subtype"), NAME_MAX), text=_clean(event.get("result"), TEXT_MAX, one_line=False), ok=event.get("is_error") is False)]
    if kind != "system" or not isinstance(event.get("task_id"), str):
        return []
    agent = event["task_id"][:64]
    # Commands in the background are "tasks" too; only a subagent has a type.
    if event.get("subtype") == "task_started" and event.get("task_type") == "local_agent":
        role = _clean(event.get("subagent_type"), NAME_MAX)
        return [SessionEvent("started", agent, name=_clean(event.get("description"), NAME_MAX) or role, role=role)]
    if event.get("subtype") == "task_notification":
        return [SessionEvent("ended", agent, _clean(event.get("summary"), TEXT_MAX, one_line=False), ok=event.get("status") == "completed")]
    return []


class OutputReader:
    """Cuts the output into events. ``offset`` is where a reader that starts again has to go on."""

    def __init__(self, offset: int = 0) -> None:
        self.offset = offset
        self._rest = b""
        self._agents: set[str] = set()
        self._skipping = False

    def feed(self, chunk: bytes) -> list[SessionEvent]:
        *lines, self._rest = (self._rest + chunk).split(b"\n")
        found: list[SessionEvent] = []
        for line in lines:
            self.offset += len(line) + 1
            if self._skipping:  # the end of a line that was too long
                self._skipping = False
                continue
            found += self._known(parse(line))
        if len(self._rest) > MAX_LINE:
            self.offset += len(self._rest)
            self._rest, self._skipping = b"", True
        return found

    def _known(self, events: list[SessionEvent]) -> list[SessionEvent]:
        """An ``ended`` only for a subagent that started (background commands end with one too)."""

        kept = []
        for e in events:
            if e.kind == "started":
                self._agents.add(e.agent)
            if e.kind == "ended" and e.agent not in self._agents:
                continue
            kept.append(e)
        return kept

    def resume(self, agents: set[str]) -> None:
        """The subagents that started before ``offset``."""

        self._agents |= agents
