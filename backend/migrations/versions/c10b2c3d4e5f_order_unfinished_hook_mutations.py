"""Store per-hook mutation order, earlier schedules, and private close references.

Revision ID: c10b2c3d4e5f
Revises: c10a1b2c3d4e
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "c10b2c3d4e5f"
down_revision = "c10a1b2c3d4e"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("chat_unfinished_hooks", sa.Column("last_turn_seq", sa.BigInteger(), nullable=True))
    op.add_column("chat_unfinished_hooks", sa.Column("last_turn_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("chat_unfinished_hooks", sa.Column("previous_due_dates", postgresql.ARRAY(sa.Date()), nullable=True))
    op.add_column(
        "chat_unfinished_hooks", sa.Column("match_only", sa.Boolean(), server_default=sa.false(), nullable=False)
    )


def downgrade() -> None:
    op.execute(sa.text("DELETE FROM chat_unfinished_hooks WHERE match_only"))
    op.drop_column("chat_unfinished_hooks", "match_only")
    op.drop_column("chat_unfinished_hooks", "previous_due_dates")
    op.drop_column("chat_unfinished_hooks", "last_turn_at")
    op.drop_column("chat_unfinished_hooks", "last_turn_seq")
