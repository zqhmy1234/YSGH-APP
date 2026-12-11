"""C-12: add chat_state_pointers table and monotonic turn sequence.

Revision ID: c12a3b4c5d6e
Revises: c11b3c4d5e6f
Create Date: 2026-12-03
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "c12a3b4c5d6e"
down_revision: str | Sequence[str] | None = "c11b3c4d5e6f"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(sa.text("CREATE SEQUENCE IF NOT EXISTS chat_state_turn_seq START WITH 1 INCREMENT BY 1"))
    op.create_table(
        "chat_state_pointers",
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=False),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "conversation_id",
            postgresql.UUID(as_uuid=False),
            nullable=False,
        ),
        sa.Column("current_topic", sa.String(length=120), nullable=True),
        sa.Column("emotional_tone", sa.String(length=64), nullable=True),
        sa.Column(
            "unanswered_items",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("last_user_message_id", postgresql.UUID(as_uuid=False), nullable=True),
        sa.Column("last_reply_message_id", postgresql.UUID(as_uuid=False), nullable=True),
        sa.Column(
            "last_turn_seq",
            sa.BigInteger(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column("last_turn_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "version",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.PrimaryKeyConstraint("user_id", "conversation_id", name="pk_chat_state_pointers"),
    )
    op.create_index(
        "ix_chat_state_pointers_user_updated",
        "chat_state_pointers",
        ["user_id", "updated_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_chat_state_pointers_user_updated", table_name="chat_state_pointers")
    op.drop_table("chat_state_pointers")
    op.execute(sa.text("DROP SEQUENCE IF EXISTS chat_state_turn_seq"))
