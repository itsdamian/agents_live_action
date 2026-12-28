"""Staffing proposals of all projects: start one, look at it, decide (plan sections 7.2, 8; Task 39, 40).

The graph (``core/staffing_graph.py``) works in its own checkpointed thread; the
``staffing_proposals`` row is what the REST API reads. A proposal waiting for its review survives a
restart. One still being worked out does not: its row is marked failed when it is next looked at, and
the person starts another (nothing has been changed by then).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime

from core.staffing_graph import StaffingGraph, StaffingOps
from core.stores import ProposalRecord, ProposalRepository
from models.staffing import storable

logger = logging.getLogger(__name__)

EVENT_STAFFING_PROGRESS = "staffing:progress"
EVENT_STAFFING_PROPOSAL = "staffing:proposal"
EVENT_STAFFING_APPLIED = "staffing:applied"
EVENT_STAFFING_FAILED = "staffing:failed"
_INTERRUPTED = "後端重新啟動，評估中斷了，請再評估一次。"


class StaffingRefused(Exception):
    """``status`` is the HTTP status; ``extra`` goes into the body next to ``detail``."""

    def __init__(self, status: int, detail: str, **extra) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail
        self.extra = extra


class StaffingService:
    def __init__(
        self,
        *,
        repo: ProposalRepository,
        ops: StaffingOps,
        publish: Callable[[str, str, dict], Awaitable[None]],
        checkpointer=None,
        clock: Callable[[], datetime] = datetime.now,
    ) -> None:
        self._repo = repo
        self._ops = ops
        self._publish_event = publish
        self._clock = clock
        self._graph = StaffingGraph(_WithPhases(ops, self), checkpointer)
        self._jobs: dict[str, asyncio.Task] = {}  # by proposal id
        self._phases: dict[str, str] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    async def stop(self) -> None:
        jobs = list(self._jobs.values())
        for job in jobs:
            job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)

    # -- requests --

    async def start(self, project_id: str) -> str:
        """Begin working out a proposal; its id. The project's readiness and budget are checked by the caller."""

        open_one = await self._current(await self._repo.get_open(project_id))
        record = ProposalRecord(id=str(uuid.uuid4()), project_id=project_id, status="running", created_at=self._clock())
        # Registered before the row exists, so nobody takes it for one a restart left behind.
        self._phases[record.id] = "scan"
        if (open_one is not None and open_one.unfinished) or not await self._repo.create(record):
            self._phases.pop(record.id)
            other = open_one if open_one is not None and open_one.unfinished else await self._repo.get_open(project_id)
            raise StaffingRefused(409, "這個專案已經有一份還沒決定的提案。", proposal_id=other.id if other else None)
        job = asyncio.create_task(self._work_out(project_id, record.id))
        self._jobs[record.id] = job
        job.add_done_callback(lambda _: self._jobs.pop(record.id, None))
        return record.id

    async def open_id(self, project_id: str) -> str | None:
        record = await self._current(await self._repo.get_open(project_id))
        return record.id if record is not None and record.unfinished else None

    async def view(self, project_id: str, proposal_id: str) -> dict | None:
        record = await self._current(await self._find(project_id, proposal_id))
        return None if record is None else self._view(record)

    async def decide(self, project_id: str, proposal_id: str, body: object) -> dict:
        """``accept`` (as proposed or with changes) or ``reject``; the new state. A change that is not
        acceptable is a 422 and the proposal goes on waiting."""

        if (not isinstance(body, dict) or set(body) - {"action", "proposal"}
                or body.get("action") not in ("accept", "reject")):
            raise StaffingRefused(422, "action 只能是 accept 或 reject。")
        if not storable(body):
            raise StaffingRefused(422, "修改後的提案不合格。",
                                  errors=[{"field": "", "message": "內容含有無法儲存的字元"}])
        record = await self._find(project_id, proposal_id)
        if record is None:
            raise StaffingRefused(404, "找不到這份提案。")
        lock = self._locks.setdefault(record.id, asyncio.Lock())  # the id as stored, however it was written
        if lock.locked():
            raise StaffingRefused(409, "這份提案正在處理中。")
        decision = {"action": body["action"], "proposal": body.get("proposal")}
        # Shielded, with the lock inside: a client that hangs up neither stops an accepted proposal
        # half way nor lets a second decision in while the first one is at work.
        return await asyncio.shield(asyncio.ensure_future(self._decide(project_id, record.id, decision, lock)))

    async def _decide(self, project_id: str, proposal_id: str, decision: dict, lock: asyncio.Lock) -> dict:
        async with lock:
            record = await self._current(await self._repo.get(proposal_id))
            if record.status != "awaiting_review":
                raise StaffingRefused(409, "這份提案現在不能決定。")
            outcome = await self._graph.decide(project_id, record.id, decision)
            if outcome is None:  # e.g. the checkpointer was in memory and the process is a new one
                await self._fail(project_id, record.id, "找不到這份提案的進度，請再評估一次。")
                raise StaffingRefused(409, "找不到這份提案的進度，請再評估一次。")
            if outcome["status"] == "awaiting_review":
                # The row keeps the proposal as it was; what is wrong with the change goes back to the person.
                raise StaffingRefused(422, "修改後的提案不合格。", errors=outcome["errors"])
            await self._store(record.id, outcome, decided_at=self._clock())
            if outcome["status"] == "applied":
                await self._publish(project_id, EVENT_STAFFING_APPLIED, record.id, effective=outcome["effective"])
            await self._forget(project_id, record.id)
            after = await self._repo.get(record.id)
            return {**self._view(after), "effective": outcome["effective"], "decision_used": outcome["decision_used"]}

    # -- the job --

    async def _work_out(self, project_id: str, proposal_id: str) -> None:
        try:
            outcome = await self._graph.start(project_id, proposal_id)
            await self._store(proposal_id, outcome)
            await self._publish(project_id, EVENT_STAFFING_PROPOSAL, proposal_id, proposal=outcome["proposal"],
                                errors=outcome["errors"], fallback=outcome["fallback"])
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Staffing proposal %s of project %s failed", proposal_id, project_id)
            await self._fail(project_id, proposal_id, "評估失敗，詳情請看後端日誌。")
        finally:
            self._phases.pop(proposal_id, None)

    async def _store(self, proposal_id: str, outcome: dict, decided_at: datetime | None = None) -> None:
        await self._repo.update(proposal_id, status=outcome["status"], proposal=outcome["proposal"],
                                errors=outcome["errors"], fallback=outcome["fallback"], decided_at=decided_at)

    async def _fail(self, project_id: str, proposal_id: str, message: str) -> None:
        await self._repo.update(proposal_id, status="failed", proposal=None, errors=[{"field": "", "message": message}],
                                fallback=False, decided_at=self._clock())
        await self._publish(project_id, EVENT_STAFFING_FAILED, proposal_id, error=message)
        await self._forget(project_id, proposal_id)

    async def _forget(self, project_id: str, proposal_id: str) -> None:
        self._locks.pop(proposal_id, None)
        try:
            await self._graph.forget(project_id, proposal_id)
        except Exception:  # only space is lost
            logger.exception("Could not remove the checkpoints of staffing proposal %s", proposal_id)

    async def _find(self, project_id: str, proposal_id: str) -> ProposalRecord | None:
        try:
            record = await self._repo.get(str(uuid.UUID(proposal_id)))
        except ValueError:
            return None
        return record if record is not None and record.project_id == project_id else None

    async def _current(self, record: ProposalRecord | None) -> ProposalRecord | None:
        """The record, after closing one that an earlier process was still working on."""

        if record is None or record.status != "running" or record.id in self._phases:
            return record
        # The job may have finished since the row was read. It writes the row before it lets go of its
        # phase, so a row that still says running now has nobody working on it.
        record = await self._repo.get(record.id)
        if record.status != "running":
            return record
        await self._fail(record.project_id, record.id, _INTERRUPTED)
        return await self._repo.get(record.id)

    def _view(self, record: ProposalRecord) -> dict:
        phase = self._phases.get(record.id) if record.status == "running" else None
        return {"proposal_id": record.id, "status": record.status, "phase": phase, "proposal": record.proposal,
                "errors": record.errors, "fallback": record.fallback}

    async def phase_reached(self, project_id: str, proposal_id: str, phase: str) -> None:
        self._phases[proposal_id] = phase
        await self._publish(project_id, EVENT_STAFFING_PROGRESS, proposal_id, phase=phase)

    async def _publish(self, project_id: str, event: str, proposal_id: str, **data) -> None:
        with contextlib.suppress(Exception):  # events are a convenience; the row is the truth
            await self._publish_event(project_id, event, {"proposal_id": proposal_id, **data})


class _WithPhases:
    """The given operations, with ``progress`` going to the service."""

    def __init__(self, ops: StaffingOps, service: StaffingService) -> None:
        self._ops = ops
        self._service = service

    def __getattr__(self, name: str):
        return getattr(self._ops, name)

    async def progress(self, project_id: str, proposal_id: str, phase: str) -> None:
        await self._service.phase_reached(project_id, proposal_id, phase)
