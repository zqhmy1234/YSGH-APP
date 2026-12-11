"""C-09: add chat_commitment_states table and user correction authority on chat_unfinished_hooks.

Revision ID: c09a1b2c3d4e
Revises: c10b2c3d4e5f
Create Date: 2026-12-04
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "c09a1b2c3d4e"
down_revision: str | Sequence[str] | None = "c10b2c3d4e5f"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "chat_commitment_states",
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=False),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "agreements",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("status_note", sa.String(length=120), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("user_edited_at", sa.DateTime(timezone=True), nullable=True),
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
        sa.PrimaryKeyConstraint("user_id", name="pk_chat_commitment_states"),
    )
    op.add_column(
        "chat_unfinished_hooks",
        sa.Column("previous_dedupe_keys", postgresql.ARRAY(sa.String(length=128)), nullable=True),
    )
    op.add_column(
        "chat_unfinished_hooks",
        sa.Column("user_edited", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column(
        "chat_unfinished_hooks",
        sa.Column("user_edited_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "chat_unfinished_hooks",
        sa.Column("version", sa.Integer(), nullable=False, server_default=sa.text("1")),
    )


def downgrade() -> None:
    op.drop_column("chat_unfinished_hooks", "version")
    op.drop_column("chat_unfinished_hooks", "user_edited_at")
    op.drop_column("chat_unfinished_hooks", "user_edited")
    op.drop_column("chat_unfinished_hooks", "previous_dedupe_keys")
    op.drop_table("chat_commitment_states")
