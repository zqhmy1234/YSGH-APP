"""C1 收藏↔记忆关联表（2026-11-27）：复合主键 + 双向外键级联（只删关联）

弃用 knowledge_collections.related_memory_ids（旧 JSON 存整数 ID、无外键、
无归属校验 —— 现行记忆 ID 为 m_<12hex>，传进去必挂）。本表新增不改旧列，
Agent 侧老客户端读旧字段仍可用（新关联由后端服务间端点读写）。

Revision ID: d1f2a3b4c5d7
Revises: d1f2a3b4c5d6
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d1f2a3b4c5d7"
down_revision: str | Sequence[str] | None = "d1f2a3b4c5d6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "collection_memory_links",
        sa.Column("collection_id", sa.Integer(), nullable=False),
        sa.Column("memory_id", sa.String(length=64), nullable=False),
        sa.ForeignKeyConstraint(
            ["collection_id"],
            ["knowledge_collections.id"],
            name="fk_collection_memory_links_collection",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["memory_id"],
            ["memory_entries.entry_id"],
            name="fk_collection_memory_links_memory",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("collection_id", "memory_id", name="pk_collection_memory_links"),
    )
    op.create_index(
        "ix_collection_memory_links_memory_id",
        "collection_memory_links",
        ["memory_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_collection_memory_links_memory_id", table_name="collection_memory_links")
    op.drop_table("collection_memory_links")
