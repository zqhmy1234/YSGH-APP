"""C-10: add chat_unfinished_hooks table for cross-day unfinished hooks ledger.

Revision ID: c10a1b2c3d4e
Revises: c12a3b4c5d6e
Create Date: 2026-12-04
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "c10a1b2c3d4e"
down_revision: str | Sequence[str] | None = "c12a3b4c5d6e"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "chat_unfinished_hooks",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=False),
            nullable=False,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=False),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("conversation_id", postgresql.UUID(as_uuid=False), nullable=True),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("owner", sa.String(length=24), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False, server_default=sa.text("'open'")),
        sa.Column("summary", sa.String(length=80), nullable=False),
        sa.Column("target", sa.String(length=40), nullable=True),
        sa.Column("due_date", sa.Date(), nullable=True),
        sa.Column("dedupe_key", sa.String(length=128), nullable=False),
        sa.Column("evidence_source", sa.String(length=24), nullable=False),
        sa.Column("evidence_text", sa.String(length=240), nullable=False),
        sa.Column("source_user_message_id", postgresql.UUID(as_uuid=False), nullable=True),
        sa.Column("source_reply_message_id", postgresql.UUID(as_uuid=False), nullable=True),
        sa.Column("mention_count", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("close_reason", sa.String(length=120), nullable=True),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.PrimaryKeyConstraint("id", name="pk_chat_unfinished_hooks"),
    )
    op.create_index(
        "ix_chat_unfinished_hooks_user_status_due",
        "chat_unfinished_hooks",
        ["user_id", "status", "due_date", "updated_at"],
    )
    op.create_index(
        "uq_chat_unfinished_hooks_user_open_dedupe",
        "chat_unfinished_hooks",
        ["user_id", "dedupe_key"],
        unique=True,
        postgresql_where=sa.text("status = 'open'"),
    )


def downgrade() -> None:
    op.drop_index("uq_chat_unfinished_hooks_user_open_dedupe", table_name="chat_unfinished_hooks")
    op.drop_index("ix_chat_unfinished_hooks_user_status_due", table_name="chat_unfinished_hooks")
    op.drop_table("chat_unfinished_hooks")
