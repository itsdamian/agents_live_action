"""staffing_proposals: one row per staffing proposal (live-action-hud plan 4.1, section 8; Task 39)

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-28

The unique index allows one unfinished proposal per project. ``downgrade`` drops the table; agents a
proposal has already added stay.
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = '0005'
down_revision = '0004'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'staffing_proposals',
        sa.Column('id', postgresql.UUID(as_uuid=False), nullable=False),
        sa.Column('project_id', sa.Text(), nullable=False),
        sa.Column('status', sa.Text(), nullable=False),
        sa.Column('proposal', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column('errors', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column('fallback', sa.Boolean(), server_default=sa.text('false'), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('decided_at', sa.DateTime(), nullable=True),
        sa.CheckConstraint("status IN ('running', 'awaiting_review', 'applied', 'rejected', 'failed')",
                           name=op.f('ck_staffing_proposals_status')),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_staffing_proposals')),
    )
    op.create_index('uq_staffing_proposals_open', 'staffing_proposals', ['project_id'], unique=True,
                    postgresql_where=sa.text("status IN ('running', 'awaiting_review')"))


def downgrade() -> None:
    op.drop_index('uq_staffing_proposals_open', table_name='staffing_proposals')
    op.drop_table('staffing_proposals')
