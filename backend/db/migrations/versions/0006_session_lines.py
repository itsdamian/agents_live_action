"""session lines: session_runs, session_agents, project_notes; mode and session of pipelines

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-30

specs/claude-session-lines, plan "Data Model". Existing lines stay "seats". ``downgrade`` refuses while a
line works in session mode: without the columns it would silently become a line of seats.
"""
from alembic import context, op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = '0006'
down_revision = '0005'
branch_labels = None
depends_on = None

JSONB = postgresql.JSONB(astext_type=sa.Text())


def upgrade() -> None:
    op.add_column('pipelines', sa.Column('mode', sa.Text(), server_default='seats', nullable=False))
    op.add_column('pipelines', sa.Column('session', JSONB, nullable=True))
    op.create_check_constraint(op.f('ck_pipelines_mode_valid'), 'pipelines', "mode IN ('seats', 'session')")
    op.create_table(
        'session_runs',
        sa.Column('id', sa.Text(), nullable=False),
        sa.Column('project_id', sa.Text(), nullable=False),
        sa.Column('task_id', sa.Text(), nullable=False),
        sa.Column('run_id', sa.BigInteger(), nullable=True),
        sa.Column('pipeline_id', sa.Text(), nullable=False),
        sa.Column('status', sa.Text(), nullable=False),
        sa.Column('turn', sa.Integer(), server_default='0', nullable=False),
        sa.Column('output_offset', sa.BigInteger(), server_default='0', nullable=False),
        sa.Column('resumes', sa.Integer(), server_default='0', nullable=False),
        sa.Column('prompt', sa.Text(), server_default='', nullable=False),
        sa.Column('budget_usd', sa.Numeric(precision=12, scale=6), nullable=False),
        sa.Column('cost_usd', sa.Numeric(precision=12, scale=6), server_default='0', nullable=False),
        sa.Column('tests_passed', sa.Boolean(), nullable=True),
        sa.Column('settings', JSONB, server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column('notes', JSONB, server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column('changes', JSONB, nullable=True),
        sa.Column('error', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "status IN ('working', 'testing', 'awaiting_approval', 'writing', 'done', 'failed', 'stopped')",
            name=op.f('ck_session_runs_status_valid')),
        sa.ForeignKeyConstraint(['run_id'], ['task_runs.id'], name=op.f('fk_session_runs_run_id_task_runs'), ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_session_runs')),
    )
    op.create_index('ix_session_runs_project_task', 'session_runs', ['project_id', 'task_id'], unique=False)
    op.create_table(
        'session_agents',
        sa.Column('session_id', sa.Text(), nullable=False),
        sa.Column('id', sa.Text(), nullable=False),
        sa.Column('name', sa.Text(), nullable=False),
        sa.Column('role', sa.Text(), server_default='', nullable=False),
        sa.Column('model', sa.Text(), nullable=True),
        sa.Column('status', sa.Text(), nullable=False),
        sa.Column('summary', sa.Text(), server_default='', nullable=False),
        sa.Column('input_tokens', sa.BigInteger(), server_default='0', nullable=False),
        sa.Column('output_tokens', sa.BigInteger(), server_default='0', nullable=False),
        sa.Column('cost_usd', sa.Numeric(precision=12, scale=6), server_default='0', nullable=False),
        sa.Column('started_at', sa.DateTime(), nullable=False),
        sa.Column('ended_at', sa.DateTime(), nullable=True),
        sa.CheckConstraint("status IN ('working', 'done', 'failed', 'stopped')", name=op.f('ck_session_agents_status_valid')),
        sa.ForeignKeyConstraint(['session_id'], ['session_runs.id'],
                                name=op.f('fk_session_agents_session_id_session_runs'), ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('session_id', 'id', name=op.f('pk_session_agents')),
    )
    op.create_table(
        'project_notes',
        sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column('project_id', sa.Text(), nullable=False),
        sa.Column('status', sa.Text(), nullable=False),
        sa.Column('text', sa.Text(), nullable=False),
        sa.Column('task_id', sa.Text(), nullable=True),
        sa.Column('action', sa.Text(), server_default='add', nullable=False),
        sa.Column('target_id', sa.BigInteger(), nullable=True),
        sa.Column('target_text', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.CheckConstraint("status IN ('approved', 'proposed')", name=op.f('ck_project_notes_status_valid')),
        sa.CheckConstraint("action IN ('add', 'change', 'delete')", name=op.f('ck_project_notes_action_valid')),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_project_notes')),
    )
    op.create_index('ix_project_notes_project_status', 'project_notes', ['project_id', 'status'], unique=False)


def downgrade() -> None:
    if not context.is_offline_mode():
        lines = op.get_bind().execute(sa.text("SELECT count(*) FROM pipelines WHERE mode = 'session'")).scalar()
        if lines:
            raise RuntimeError(f"{lines} line(s) work in session mode; change them to seats first")
    op.drop_index('ix_project_notes_project_status', table_name='project_notes')
    op.drop_table('project_notes')
    op.drop_table('session_agents')
    op.drop_index('ix_session_runs_project_task', table_name='session_runs')
    op.drop_table('session_runs')
    op.drop_constraint(op.f('ck_pipelines_mode_valid'), 'pipelines', type_='check')
    op.drop_column('pipelines', 'session')
    op.drop_column('pipelines', 'mode')
