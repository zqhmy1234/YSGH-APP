"""D1 多类型收件：contents 增 mime / file_name / file_kind（2026-11-27）

file_kind 是**独立于 content_type 的分发维度**：老 content_type 只有
photo/text/voice/article，新文件类型（pdf/office/image/audio/video/zip/text）
若复用它，file_kind="text" 会撞现有 _process_text、image 与 photo 语义分裂。
本迁移只加可空列 + 一个索引，老数据全 NULL → 管线继续走旧分发，零行为变更。

Revision ID: d1f2a3b4c5d6
Revises: t32b4c5d6e7f8
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d1f2a3b4c5d6"
down_revision: str | Sequence[str] | None = "t32b4c5d6e7f8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """加三列 + file_kind 过滤索引（找回原件按类型筛）。"""
    op.add_column("contents", sa.Column("mime", sa.String(length=255), nullable=True))
    op.add_column("contents", sa.Column("file_name", sa.String(length=255), nullable=True))
    op.add_column("contents", sa.Column("file_kind", sa.String(length=32), nullable=True))
    op.create_index("ix_contents_file_kind", "contents", ["file_kind"], unique=False)


def downgrade() -> None:
    """回滚：删索引与三列（无数据迁移，列可空）。"""
    op.drop_index("ix_contents_file_kind", table_name="contents")
    op.drop_column("contents", "file_kind")
    op.drop_column("contents", "file_name")
    op.drop_column("contents", "mime")
