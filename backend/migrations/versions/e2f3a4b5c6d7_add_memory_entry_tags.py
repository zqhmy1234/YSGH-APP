"""memory_entries 入库标签：category / mood / topics（2026-11-30）

统计概览需要 canonical 层直接聚合，不再依赖 App 镜像 contents.extra。
三列均先 nullable / 空数组，历史行由 backfill 脚本按 contents.extra 回填；
未回填的归「未分类/未标注」，不阻塞上线。

Revision ID: e2f3a4b5c6d7
Revises: d1f2a3b4c5d7
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "e2f3a4b5c6d7"
down_revision: str | Sequence[str] | None = "d1f2a3b4c5d7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("memory_entries", sa.Column("category", sa.String(length=50), nullable=True))
    op.add_column("memory_entries", sa.Column("mood", sa.String(length=20), nullable=True))
    op.add_column(
        "memory_entries",
        sa.Column(
            "topics",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
    )
    op.create_index(
        "ix_memory_entries_user_category_active",
        "memory_entries",
        ["user_id", "category", "valid_to"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_memory_entries_user_category_active", table_name="memory_entries")
    op.drop_column("memory_entries", "topics")
    op.drop_column("memory_entries", "mood")
    op.drop_column("memory_entries", "category")
