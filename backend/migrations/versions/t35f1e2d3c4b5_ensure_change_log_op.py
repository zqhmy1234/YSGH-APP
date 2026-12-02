"""T35 前向迁移：确保 memory_change_log.op 约束含 'update'。

背景（J4 审判 + 主理人裁决）：T17b 摘要更新需要 ``op='update'``，已在
``f6a7b8c9d0e1`` 的 CHECK 中补入；但 127.0.0.1:55432 曾被手工 ALTER 过却
没有升 alembic version，从旧备份恢复就会退回不含 'update' 的约束并让摘要
更新写 change_log 时 IntegrityError。本迁移让**全新库与存量库**都能靠
``alembic upgrade head`` 收敛，不依赖人工 ALTER 记录。

幂等策略：DROP CONSTRAINT IF EXISTS + ADD CONSTRAINT（每次执行结果一致，
不检查已有定义、不依赖 pg_constraint 文本匹配）。

数据回填不放在本迁移：407 行生产数据需要 dry-run 计划/按用户分布/冲突审计，
由 ``scripts/backfill_memories.py --dry-run/--apply`` 承担；迁移只负责 DDL 收敛。

Revision ID: t35f1e2d3c4b5
Revises: b6d9e0f1a2b3
"""
from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "t35f1e2d3c4b5"
down_revision: str | Sequence[str] | None = "b6d9e0f1a2b3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_OPS_WITH_UPDATE = "('insert', 'supersede', 'promote', 'delete', 'update')"
_OPS_LEGACY = "('insert', 'supersede', 'promote', 'delete')"


def upgrade() -> None:
    op.execute("ALTER TABLE memory_change_log DROP CONSTRAINT IF EXISTS ck_memory_change_log_op")
    op.execute(
        "ALTER TABLE memory_change_log ADD CONSTRAINT ck_memory_change_log_op "
        f"CHECK (op IN {_OPS_WITH_UPDATE})"
    )


def downgrade() -> None:
    # 注意：若库里已有 op='update' 的行，回退到旧约束会因 CHECK 违规失败——
    # 这是正确的 fail-closed 行为，需先清理这些行再 downgrade。
    op.execute("ALTER TABLE memory_change_log DROP CONSTRAINT IF EXISTS ck_memory_change_log_op")
    op.execute(
        "ALTER TABLE memory_change_log ADD CONSTRAINT ck_memory_change_log_op "
        f"CHECK (op IN {_OPS_LEGACY})"
    )
