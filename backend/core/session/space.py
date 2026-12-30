"""Where a session runs, as the orchestrator sees it (plan S5, S7).

Two implementations: :class:`core.session.fake.FakeSession` (Mock) and :class:`core.session.remote.RemoteSession`.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from typing import Protocol

from core.session.export import Export
from core.stores import SessionRecord
from models.task import Task


class SpaceError(Exception):
    """The session can not go on for a reason of ours, not of its work; the message is for the user."""


@dataclass(frozen=True)
class TurnSpec:
    """One ``claude -p``. The session's other limits come from its record."""

    prompt: str
    system: str
    timeout_s: int
    agents: dict[str, dict] = field(default_factory=dict)


@dataclass(frozen=True)
class TurnEnd:
    exit_code: int
    timed_out: bool = False
    out_of_memory: bool = False
    stderr: str = ""


@dataclass(frozen=True)
class Check:
    """The system's own test. ``passed`` is ``None`` when the project has nothing to run. ``feedback`` is
    for the session, ``report`` and ``commands`` for the user."""

    passed: bool | None
    feedback: str = ""
    report: str = ""
    commands: list[dict] = field(default_factory=list)
    files: int = 0


@dataclass(frozen=True)
class Use:
    input_tokens: int = 0  # cached or not
    output_tokens: int = 0
    cost_usd: float = 0.0


@dataclass(frozen=True)
class Account:
    """What the session has used so far, from a source it can not change. Only the split over the agents
    ("" is the lead) is the session's own word. ``active``: requests whose cost is not known yet."""

    cost_usd: float
    active: int = 0
    models: dict[str, Use] = field(default_factory=dict)
    agents: dict[str, Use] = field(default_factory=dict)
    provider: str = "anthropic"


class SessionSpace(Protocol):
    @property
    def commands(self) -> list[list[str]]:
        """What the system will run to test the work, for the lead to know."""

    @property
    def exclude(self) -> list[str]:
        """Patterns of project files that neither go in nor come back."""

    async def open(self, files: dict[str, bytes]) -> None:
        """Copy the project in; nothing runs yet."""

    async def start(self, n: int, spec: TurnSpec) -> None: ...

    async def has(self, n: int) -> bool:
        """Whether the container of turn ``n`` is there, running or not."""

    async def halt(self) -> None:
        """Nothing may cost money any more, then stop what runs. The files stay."""

    def output(self, n: int, offset: int) -> AsyncIterator[bytes]:
        """What turn ``n`` prints from ``offset`` on, until it has ended."""

    async def end_of(self, n: int) -> TurnEnd: ...

    async def account(self) -> Account: ...

    async def limit(self, budget_usd: float) -> None:
        """From now on no request once the session has cost this much in all."""

    async def result(self, base: dict[str, bytes]) -> Export:
        """The project as the session has it now; ``base`` is how it was."""

    async def check(self, n: int, files: dict[str, bytes]) -> Check:
        """The system's own test of these files."""

    async def notes(self) -> bytes | None:
        """``notes.json`` as the session wrote it: its proposals for the project notes."""

    async def close(self) -> None:
        """Stop what runs and remove everything. More than once is fine."""


SpaceFactory = Callable[[Task, SessionRecord], SessionSpace]
