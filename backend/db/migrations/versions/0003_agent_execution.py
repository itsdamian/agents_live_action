"""per-run-agent execution settings: agents.execution (live-action-hud plan 10.2a E-c1)

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-04

Null means "follow the project's execution settings", so every existing run agent keeps behaving
exactly as before the upgrade. ``downgrade`` drops the column: run agents with their own settings fall
back to the project's (lossy, by nature).
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = '0003'
down_revision = '0002'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('agents', sa.Column('execution', postgresql.JSONB(astext_type=sa.Text()), nullable=True))


def downgrade() -> None:
    op.drop_column('agents', 'execution')
