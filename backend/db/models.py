"""SQLAlchemy 2 declarative models for the HUD's database (plan section 4.1, FROZEN).

Tables of phase 1a: projects, tasks, task_runs, task_run_steps, usage_records, agents,
pipelines. The execution station adds task_run_executions (revision 0002) and
agents.execution (revision 0003, per-run-agent settings); imports is revision 0004, staffing_proposals
0005; the session lines add session_runs, session_agents, project_notes and two columns of pipelines in
0006. A later phase adds gate_decisions through a new Alembic revision. LangGraph's checkpointer creates and migrates its own tables
(``AsyncPostgresSaver.setup()``); they are not modelled here and Alembic ignores them
(see ``db.migration_filters``).

Conventions
-----------
* Timestamps are timezone-naive local times, like every ``datetime`` in the app
  (``datetime.now()``), so values round-trip unchanged.
* Money is ``numeric(12, 6)`` in the database; the repositories convert to ``float``.
* Enumerated values are ``text`` plus a named CHECK constraint (easier to migrate than a
  PostgreSQL enum type).
* There are deliberately no foreign keys to ``projects``: a project row marks "this
  project has been migrated/imported" (plan D3 (3)), so inserting a task must never
  create it implicitly. ``task_run_steps.run_id`` and ``task_run_executions.run_id`` do have one.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    ARRAY,
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    Numeric,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

# Stable constraint names: Alembic autogenerate compares them, and downgrades can drop them by name.
NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

STATUSES = ("pending", "in_progress", "awaiting_approval", "done", "failed")
PRIORITIES = ("critical", "high", "medium", "low")
APPROVALS = ("none", "after_swe", "after_qa")
TASK_SOURCES = ("yaml", "todo", "api")
RUN_OUTCOMES = ("done", "failed")
STEP_KINDS = ("station", "rework", "gate")
AGENT_KINDS = ("make", "check", "run")
PROPOSAL_STATUSES = ("running", "awaiting_review", "applied", "rejected", "failed")
LINE_MODES = ("seats", "session")
SESSION_STATUSES = ("working", "testing", "awaiting_approval", "writing", "done", "failed", "stopped")
SESSION_AGENT_STATUSES = ("working", "done", "failed", "stopped")
NOTE_STATUSES = ("approved", "proposed")
NOTE_ACTIONS = ("add", "change", "delete")
IMPORT_STATUSES = ("queued", "copying", "done", "failed")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class Project(Base):
    __tablename__ = "projects"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime)
    # Where an imported project came from (phase 3); null for projects created by dropping a folder.
    source: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    # {"llm": "mock" | {...}, "migration_notes": [...]}
    settings: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))


class TaskRow(Base):
    __tablename__ = "tasks"
    __table_args__ = (
        CheckConstraint(_in("status", STATUSES), name="status_valid"),
        CheckConstraint(_in("priority", PRIORITIES), name="priority_valid"),
        CheckConstraint(_in("approval", APPROVALS), name="approval_valid"),
        CheckConstraint(_in("source", TASK_SOURCES), name="source_valid"),
        Index("ix_tasks_project_status_priority_created", "project_id", "status", "priority", "created_at"),
    )

    project_id: Mapped[str] = mapped_column(Text, primary_key=True)
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    title: Mapped[str] = mapped_column(Text)
    description: Mapped[str] = mapped_column(Text)
    priority: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text)
    approval: Mapped[str] = mapped_column(Text, server_default="none")
    pipeline_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    rework_count: Mapped[int] = mapped_column(Integer, server_default="0")
    max_reworks: Mapped[int] = mapped_column(Integer, server_default="3")
    source: Mapped[str] = mapped_column(Text)
    source_hash: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime)
    updated_at: Mapped[datetime] = mapped_column(DateTime)


class TaskRun(Base):
    """One execution of a task (a "sticky note" in the history, plan D20)."""

    __tablename__ = "task_runs"
    __table_args__ = (
        UniqueConstraint("project_id", "task_id", "run_no"),
        CheckConstraint("outcome IS NULL OR " + _in("outcome", RUN_OUTCOMES), name="outcome_valid"),
        Index("ix_task_runs_project_task", "project_id", "task_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    project_id: Mapped[str] = mapped_column(Text)
    task_id: Mapped[str] = mapped_column(Text)
    run_no: Mapped[int] = mapped_column(Integer)
    pipeline_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Snapshot of the lineup when the run started: [{id, display_name, look, kind}]
    seats: Mapped[list] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    outcome: Mapped[str | None] = mapped_column(Text, nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    rework_count: Mapped[int] = mapped_column(Integer, server_default="0")
    started_at: Mapped[datetime] = mapped_column(DateTime)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    cost_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6), server_default="0")
    input_tokens: Mapped[int] = mapped_column(BigInteger, server_default="0")
    output_tokens: Mapped[int] = mapped_column(BigInteger, server_default="0")
    # True for runs created when an existing tasks.yaml project was migrated (plan D3 (3)).
    imported: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))


class TaskRunStep(Base):
    __tablename__ = "task_run_steps"
    __table_args__ = (
        UniqueConstraint("run_id", "seq"),
        CheckConstraint(_in("kind", STEP_KINDS), name="kind_valid"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    run_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("task_runs.id", ondelete="CASCADE")
    )
    seq: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(Text)
    station: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str | None] = mapped_column(Text, nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    at: Mapped[datetime] = mapped_column(DateTime)


class TaskRunExecution(Base):
    """One pass of an execution station ("run" seat) in a task run (execution-station plan E10).

    ``seq`` counts the passes of that station within the run (1, 2, ... after each rework);
    ``commands`` holds one entry per command (argv, exit code, duration, flags) but never the
    output, which lives in the report deliverable named by ``report_path``.
    """

    __tablename__ = "task_run_executions"
    __table_args__ = (UniqueConstraint("run_id", "station", "seq"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    run_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("task_runs.id", ondelete="CASCADE")
    )
    seq: Mapped[int] = mapped_column(Integer)
    station: Mapped[str] = mapped_column(Text)
    passed: Mapped[bool] = mapped_column(Boolean)
    commands: Mapped[list] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    report_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    at: Mapped[datetime] = mapped_column(DateTime)


class UsageRecordRow(Base):
    """One LLM call; the source of truth for spend (plan D20)."""

    __tablename__ = "usage_records"
    __table_args__ = (Index("ix_usage_records_project_task_created", "project_id", "task_id", "created_at"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    project_id: Mapped[str] = mapped_column(Text)
    task_id: Mapped[str] = mapped_column(Text)
    provider: Mapped[str] = mapped_column(Text)
    model: Mapped[str] = mapped_column(Text)
    input_tokens: Mapped[int] = mapped_column(BigInteger)
    output_tokens: Mapped[int] = mapped_column(BigInteger)
    cost: Mapped[Decimal] = mapped_column(Numeric(12, 6))
    created_at: Mapped[datetime] = mapped_column(DateTime)


class AgentRow(Base):
    __tablename__ = "agents"
    __table_args__ = (CheckConstraint(_in("kind", AGENT_KINDS), name="kind_valid"),)

    project_id: Mapped[str] = mapped_column(Text, primary_key=True)
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    builtin: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    kind: Mapped[str] = mapped_column(Text)
    display_name: Mapped[str] = mapped_column(Text)
    duty: Mapped[str] = mapped_column(Text)
    look: Mapped[str] = mapped_column(Text)
    system_prompt: Mapped[str] = mapped_column(Text)
    # null = follow the project default; "mock" or {"provider", "model"} (plan D21). No api_key_env.
    llm: Mapped[dict | str | None] = mapped_column(JSONB, nullable=True)
    max_retries: Mapped[int] = mapped_column(Integer, server_default="3")
    # Run agents only: own execution settings; null = follow the project's (revision 0003).
    execution: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime)
    updated_at: Mapped[datetime] = mapped_column(DateTime)


class PipelineRow(Base):
    __tablename__ = "pipelines"
    __table_args__ = (
        # At most one default pipeline per project.
        Index(
            "uq_pipelines_project_default",
            "project_id",
            unique=True,
            postgresql_where=text("is_default"),
        ),
        CheckConstraint(_in("mode", LINE_MODES), name="mode_valid"),
    )

    project_id: Mapped[str] = mapped_column(Text, primary_key=True)
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    is_default: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    seats: Mapped[list[str]] = mapped_column(ARRAY(Text))
    pending_seats: Mapped[list[str] | None] = mapped_column(ARRAY(Text), nullable=True)
    route: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    # "session": a task is one Claude Code session, set up by ``session`` (models.session_line; revision 0006).
    mode: Mapped[str] = mapped_column(Text, server_default="seats")
    session: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime)


class ImportRow(Base):
    """One import of somebody else's code as a project (plan section 8; revision 0004)."""

    __tablename__ = "imports"
    __table_args__ = (CheckConstraint(_in("status", IMPORT_STATUSES), name="status"),)

    id: Mapped[str] = mapped_column(UUID(as_uuid=False), primary_key=True)
    project_id: Mapped[str] = mapped_column(Text)
    source: Mapped[dict] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(Text)
    stats: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class StaffingProposalRow(Base):
    """One staffing proposal (plan section 8; revision 0005)."""

    __tablename__ = "staffing_proposals"
    __table_args__ = (
        CheckConstraint(_in("status", PROPOSAL_STATUSES), name="status"),
        # At most one unfinished proposal per project.
        Index("uq_staffing_proposals_open", "project_id", unique=True,
              postgresql_where=text("status IN ('running', 'awaiting_review')")),
    )

    id: Mapped[str] = mapped_column(UUID(as_uuid=False), primary_key=True)
    project_id: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text)
    proposal: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    errors: Mapped[list] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    fallback: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    created_at: Mapped[datetime] = mapped_column(DateTime)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class SessionRunRow(Base):
    """The Claude Code session of one task run (specs/claude-session-lines, plan S7-S11; revision 0006)."""

    __tablename__ = "session_runs"
    __table_args__ = (
        CheckConstraint(_in("status", SESSION_STATUSES), name="status_valid"),
        Index("ix_session_runs_project_task", "project_id", "task_id"),
    )

    # Also the id of the runner's containers and of the gateway's account.
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    project_id: Mapped[str] = mapped_column(Text)
    task_id: Mapped[str] = mapped_column(Text)
    run_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("task_runs.id", ondelete="CASCADE"), nullable=True
    )
    pipeline_id: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text)
    # The turn under way (1, 2, ...) and how much of its output has been read.
    turn: Mapped[int] = mapped_column(Integer, server_default="0")
    output_offset: Mapped[int] = mapped_column(BigInteger, server_default="0")
    resumes: Mapped[int] = mapped_column(Integer, server_default="0")
    # What the turn under way was told, to start it again if the backend stopped before it began.
    prompt: Mapped[str] = mapped_column(Text, server_default="")
    budget_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6))
    cost_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6), server_default="0")
    # Did the system's own test pass? null: none was run.
    tests_passed: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    # What the task started with, so a rework and a resume see the same: the line's settings, the notes.
    settings: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    notes: Mapped[list] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    # The changed files, without their content.
    changes: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime)
    updated_at: Mapped[datetime] = mapped_column(DateTime)


class SessionAgentRow(Base):
    """The lead ("lead") or a subagent of a session."""

    __tablename__ = "session_agents"
    __table_args__ = (CheckConstraint(_in("status", SESSION_AGENT_STATUSES), name="status_valid"),)

    session_id: Mapped[str] = mapped_column(
        Text, ForeignKey("session_runs.id", ondelete="CASCADE"), primary_key=True
    )
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    role: Mapped[str] = mapped_column(Text, server_default="")
    model: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(Text)
    summary: Mapped[str] = mapped_column(Text, server_default="")
    input_tokens: Mapped[int] = mapped_column(BigInteger, server_default="0")
    output_tokens: Mapped[int] = mapped_column(BigInteger, server_default="0")
    cost_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6), server_default="0")
    started_at: Mapped[datetime] = mapped_column(DateTime)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class ProjectNoteRow(Base):
    """A note every session of the project reads, or a lead's proposal for one (plan S14)."""

    __tablename__ = "project_notes"
    __table_args__ = (
        CheckConstraint(_in("status", NOTE_STATUSES), name="status_valid"),
        CheckConstraint(_in("action", NOTE_ACTIONS), name="action_valid"),
        Index("ix_project_notes_project_status", "project_id", "status"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    project_id: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text)
    text: Mapped[str] = mapped_column(Text)
    task_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    # A proposal: what it does, to which note, and how that note read at the time.
    action: Mapped[str] = mapped_column(Text, server_default="add")
    target_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    target_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime)
    updated_at: Mapped[datetime] = mapped_column(DateTime)
