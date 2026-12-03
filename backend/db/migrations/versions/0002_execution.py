"""execution station: agents.kind accepts 'run', new table task_run_executions

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-01

Written by hand (autogenerate does not see CHECK constraints). ``downgrade`` is lossy by
nature: it removes the execution records and every ``run`` agent (and its seat in any
pipeline), because the old CHECK constraint could not hold them.
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = '0002'
down_revision = '0001'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint(op.f('ck_agents_kind_valid'), 'agents', type_='check')
    op.create_check_constraint(op.f('ck_agents_kind_valid'), 'agents', "kind IN ('make', 'check', 'run')")
    op.create_table('task_run_executions',
    sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
    sa.Column('run_id', sa.BigInteger(), nullable=False),
    sa.Column('seq', sa.Integer(), nullable=False),
    sa.Column('station', sa.Text(), nullable=False),
    sa.Column('passed', sa.Boolean(), nullable=False),
    sa.Column('commands', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'[]'::jsonb"), nullable=False),
    sa.Column('report_path', sa.Text(), nullable=True),
    sa.Column('at', sa.DateTime(), nullable=False),
    sa.ForeignKeyConstraint(['run_id'], ['task_runs.id'], name=op.f('fk_task_run_executions_run_id_task_runs'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_task_run_executions')),
    sa.UniqueConstraint('run_id', 'station', 'seq', name=op.f('uq_task_run_executions_run_id_station_seq'))
    )


def downgrade() -> None:
    op.drop_table('task_run_executions')
    # Take the run seats out of every pipeline, then the run agents themselves.
    for column in ('seats', 'pending_seats'):
        op.execute(
            f"UPDATE pipelines p SET {column} = ARRAY("
            f"SELECT s FROM unnest(p.{column}) WITH ORDINALITY AS t(s, n) "
            "WHERE s NOT IN (SELECT a.id FROM agents a WHERE a.project_id = p.project_id AND a.kind = 'run') "
            "ORDER BY n) "
            f"WHERE p.{column} IS NOT NULL"
        )
    op.execute("DELETE FROM agents WHERE kind = 'run'")
    op.drop_constraint(op.f('ck_agents_kind_valid'), 'agents', type_='check')
    op.create_check_constraint(op.f('ck_agents_kind_valid'), 'agents', "kind IN ('make', 'check')")
