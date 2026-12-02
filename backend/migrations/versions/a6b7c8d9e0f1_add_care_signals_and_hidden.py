"""第 6 项 T01：chat_messages.hidden + care_signals / care_fallback_cooldown。

依据：设计稿 §四（hidden 消息机制）、§六（发不发规则）、大修清单 #7/#8。
  - hidden 为 NOT NULL DEFAULT false：老行零改动即可读，用户历史默认全可见；
  - care_signals 的 (user_id, content_id, source) 唯一索引是去重硬约束；
    content_id 可空，PG 唯一索引对含 NULL 的键不判重（允许多条无锚点信号）；
  - rotation_seq 是用户内信号序号（1 起），供文案挑选做 rotation_seq % N
    确定性轮转；UUID 主键无法取模，故独立成列；
  - 两张新表的所有枚举列用字符串 + server_default，不建 CHECK（规则层收敛）；
  - downgrade 只 drop 本 revision 新增的列/表/索引，不碰任何存量对象。

Revision ID: a6b7c8d9e0f1
Revises: 9b8c7d6e5f40
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision: str = "a6b7c8d9e0f1"
down_revision: str | Sequence[str] | None = "9b8c7d6e5f40"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CARE_SIGNAL_USER_IDX = "ix_care_signals_user_id"
_CARE_SIGNAL_UQ_IDX = "uq_care_signals_user_content_source"


def upgrade() -> None:
    """加 hidden 列 + 建两张关怀表。"""
    op.add_column(
        "chat_messages",
        sa.Column("hidden", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )

    op.create_table(
        "care_signals",
        sa.Column(
            "id", UUID(as_uuid=False), primary_key=True, server_default=sa.text("gen_random_uuid()")
        ),
        sa.Column("user_id", UUID(as_uuid=False), nullable=False),
        # 用户内自增序号：设计稿 §五的 signal.id % N 在 UUID 主键下不可行，
        # 确定性轮转改用 rotation_seq % N；由写入方按 count(*)+1 显式赋值。
        sa.Column("rotation_seq", sa.Integer(), nullable=False),
        sa.Column("content_id", sa.String(length=64), nullable=True),
        sa.Column("source", sa.String(length=32), nullable=False),
        sa.Column("detected_label", sa.String(length=32), nullable=False),
        sa.Column("confidence", sa.Float(), nullable=True),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("text_ref", sa.String(length=512), nullable=True),
        sa.Column(
            "crisis_level", sa.String(length=16), nullable=False, server_default=sa.text("'none'")
        ),
        sa.Column("status", sa.String(length=24), nullable=False, server_default=sa.text("'NEW'")),
        sa.Column("decision", sa.String(length=32), nullable=True),
        sa.Column("skip_reason", sa.String(length=128), nullable=True),
        sa.Column("retry_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("rollback_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("fallback_sent", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("terminal_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index(_CARE_SIGNAL_USER_IDX, "care_signals", ["user_id"], unique=False)
    op.create_index(
        _CARE_SIGNAL_UQ_IDX,
        "care_signals",
        ["user_id", "content_id", "source"],
        unique=True,
    )

    op.create_table(
        "care_fallback_cooldown",
        sa.Column("user_id", UUID(as_uuid=False), primary_key=True),
        sa.Column("last_fallback_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    """只回退本 revision：先删新表/索引，再 drop hidden 列。"""
    op.drop_table("care_fallback_cooldown")
    op.drop_index(_CARE_SIGNAL_UQ_IDX, table_name="care_signals")
    op.drop_index(_CARE_SIGNAL_USER_IDX, table_name="care_signals")
    op.drop_table("care_signals")
    op.drop_column("chat_messages", "hidden")
