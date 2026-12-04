"""C-11: add user_context_invariants table.

Stores user-confirmed addressing, promises, taboos, and relationship years.
Legacy accounts need no backfill: an absent row projects as an empty/unknown
snapshot without fabricated defaults.

Revision ID: c11a2b3c4d5e
Revises: e2f3a4b5c6d7
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "c11a2b3c4d5e"
down_revision: str | Sequence[str] | None = "e2f3a4b5c6d7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "user_context_invariants",
        sa.Column("user_id", postgresql.UUID(as_uuid=False), nullable=False),
        sa.Column("address_user", sa.String(length=80), nullable=True),
        sa.Column(
            "address_people",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "promises",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "taboos",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("relationship_years", sa.String(length=80), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("user_id"),
    )


def downgrade() -> None:
    op.drop_table("user_context_invariants")
