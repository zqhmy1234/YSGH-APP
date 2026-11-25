"""第25项 T02：persons 表新增六维 13 列（增量，不回填、不删列、不加破坏性约束）。

依据：增量架构 §1.1（列定义表）、§1.4（迁移策略）。
  - 全部新增列带 server_default 或可空，老行零改动即可读；
  - relation 列、RELATIONS 五值枚举、valid_relation 全部不动；
  - JSON 列用 postgresql.JSONB，与 ORM 声明一致；数组默认走 '[]'::jsonb；
  - 派生列 closeness_band / effective_state 不落库。

Revision ID: 9b8c7d6e5f40
Revises: t35f1e2d3c4b5
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "9b8c7d6e5f40"
down_revision: str | Sequence[str] | None = "t35f1e2d3c4b5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# 新增列清单（upgrade 正序、downgrade 逆序都用同一份，杜绝两处漂移）。
NEW_COLUMNS: tuple[str, ...] = (
    "origin",
    "type_label",
    "closeness",
    "closeness_overridden",
    "generation_delta",
    "rank",
    "side",
    "exchange",
    "phase_state",
    "phase_events",
    "kin_term",
    "valid_from",
    "valid_to",
)


def upgrade() -> None:
    """加 13 列：可空列直接加，NOT NULL 列一律带 server_default（PG 回填老行为默认值）。"""
    op.add_column(
        "persons",
        sa.Column("origin", sa.String(length=24), nullable=False, server_default=sa.text("'other_unknown'")),
    )
    op.add_column(
        "persons",
        sa.Column("type_label", JSONB(), nullable=True, server_default=sa.text("'[]'::jsonb")),
    )
    op.add_column("persons", sa.Column("closeness", sa.SmallInteger(), nullable=True))
    op.add_column(
        "persons",
        sa.Column("closeness_overridden", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column(
        "persons",
        sa.Column("generation_delta", sa.SmallInteger(), nullable=False, server_default=sa.text("0")),
    )
    op.add_column("persons", sa.Column("rank", sa.String(length=16), nullable=True))
    op.add_column(
        "persons",
        sa.Column("side", sa.String(length=16), nullable=False, server_default=sa.text("'na'")),
    )
    op.add_column("persons", sa.Column("exchange", JSONB(), nullable=True))
    op.add_column("persons", sa.Column("phase_state", JSONB(), nullable=True))
    op.add_column(
        "persons",
        sa.Column("phase_events", JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
    )
    op.add_column("persons", sa.Column("kin_term", sa.String(length=80), nullable=True))
    op.add_column("persons", sa.Column("valid_from", sa.Date(), nullable=True))
    op.add_column("persons", sa.Column("valid_to", sa.Date(), nullable=True))


def downgrade() -> None:
    """仅 drop 这 13 列；老列与索引一概不动。"""
    for name in reversed(NEW_COLUMNS):
        op.drop_column("persons", name)
