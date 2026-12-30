"""Where a session runs, as the orchestrator sees it (plan S5, S7).

Two implementations: :class:`core.session.fake.FakeSession` (Mock) and the runner with the gateway.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from typing import Protocol

from core.stores import SessionRecord
from models.task import Task


@dataclass(frozen=True)
class TurnSpec:
    """One ``claude -p``. The session's limits come from its record."""

    prompt: str
    system: str
    agents: dict[str, dict] = field(default_factory=dict)


@dataclass(frozen=True)
class TurnEnd:
    exit_code: int
    timed_out: bool = False
    out_of_memory: bool = False
    stderr: str = ""


@dataclass(frozen=True)
class Check:
    """The system's own test. ``passed`` is ``None`` when the project has nothing to run."""

    passed: bool | None
    report: str = ""


class SessionSpace(Protocol):
    async def open(self) -> None:
        """Copy the project in; nothing runs yet."""

    async def start(self, n: int, spec: TurnSpec) -> None: ...

    def output(self, n: int, offset: int) -> AsyncIterator[bytes]:
        """What turn ``n`` prints from ``offset`` on, until it has ended."""

    async def end_of(self, n: int) -> TurnEnd: ...

    async def spent(self) -> float:
        """What the session has cost so far in USD, from a source it can not change."""

    async def check(self, n: int) -> Check: ...

    async def close(self) -> None:
        """Stop what runs and remove everything. More than once is fine."""


SpaceFactory = Callable[[Task, SessionRecord], SessionSpace]
