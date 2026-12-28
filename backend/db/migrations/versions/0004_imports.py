"""imports: one row per project import (live-action-hud plan 4.1, section 8; Task 36)

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-28

``downgrade`` drops the table; the imported projects themselves (folders and rows) stay.
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = '0004'
down_revision = '0003'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'imports',
        sa.Column('id', postgresql.UUID(as_uuid=False), nullable=False),
        sa.Column('project_id', sa.Text(), nullable=False),
        sa.Column('source', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column('status', sa.Text(), nullable=False),
        sa.Column('stats', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column('error', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('finished_at', sa.DateTime(), nullable=True),
        sa.CheckConstraint("status IN ('queued', 'copying', 'done', 'failed')", name=op.f('ck_imports_status')),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_imports')),
    )


def downgrade() -> None:
    op.drop_table('imports')
