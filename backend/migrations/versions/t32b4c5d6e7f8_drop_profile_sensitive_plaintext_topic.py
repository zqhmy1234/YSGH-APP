"""T32 / BACKEND-B3-PROFILE-CRYPTO 放行收尾：删除 profile_sensitive 旧明文列。

放行依据（三项缺一不可，均已在仓库留存）：
  * 观察期届满复验：docs/evidence/backend-step3-observation-expiry-check-20261125.md
    （观察期 11-20 22:24 届满，11-25 复验结论为"届满未放行、待用户书面决定"）；
  * 回滚备份：deploy/backup/pg/pre_t32_enforced_20261126_235929.dump
    （965KB，pg_restore --list 可解析，archive created 2026-11-26 15:59 UTC）；
  * 用户书面放行：2026-11-26 23:39 / 23:58，两项决定——切 sensitivity_mode
    默认 enforced、授权删除旧明文列。

只删除明文列 topic 及其专属唯一约束 profile_sensitive_user_id_topic_key；
blind index 唯一约束 profile_sensitive_user_id_topic_hash_key 保留为去重兜底。
ORM 的 topic 是加解密 property（读 topic_enc / 写 topic_enc+topic_hash），
不映射物理列，因此删列后上层 API/导出/回响调用方零改动。

Revision ID: t32b4c5d6e7f8
Revises: a6b7c8d9e0f1
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa

revision: str = "t32b4c5d6e7f8"
down_revision: str | Sequence[str] | None = "a6b7c8d9e0f1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_PLAINTEXT_UQ = "profile_sensitive_user_id_topic_key"


def upgrade() -> None:
    """删除明文列及其旧唯一约束；topic_hash 唯一约束保留。"""
    op.drop_constraint(_PLAINTEXT_UQ, "profile_sensitive", type_="unique")
    op.drop_column("profile_sensitive", "topic")


def downgrade() -> None:
    """回滚：重建可空明文列与旧唯一约束（密文列/blind index 不动）。"""
    op.add_column("profile_sensitive", sa.Column("topic", sa.String(), nullable=True))
    op.create_unique_constraint(_PLAINTEXT_UQ, "profile_sensitive", ["user_id", "topic"])
