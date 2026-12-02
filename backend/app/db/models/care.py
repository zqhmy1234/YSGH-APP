"""第 6 项情绪关怀 · 信号与冷却 ORM（care_signals / care_fallback_cooldown）。

设计要点：情绪关怀走**同一个 Agent**、按普通消息处理（不设独立「关怀轮」）；
系统代发的关怀消息由 backend 端点隐藏，用户页面不展示（保人感）。

两张表各管一件事，互不混用：
  · care_signals           —— 一条被检测到的情绪信号 + 状态机 + 原文锚点；
  · care_fallback_cooldown —— 用户级兜底话术冷却（防骚扰）。

关键约束：
  1. `care_signals` 的 `(user_id, content_id, source)` **唯一索引**是去重的唯一依据。
     `content_id` 可空——PG/SQLite 的唯一索引对含 NULL 的键不判重，
     即"没有内容锚点的信号"允许多条，符合预期（不做内存级去重）。
  2. `status` / `decision` / `crisis_level` 都是字符串枚举但**不建 DB CHECK**：
     规则层用常量白名单收敛，新增状态只改代码、不改迁移。
  3. 所有时间列 tz-aware；`created_at` 走 DB 时钟，避免多进程时钟漂移。
  4. `rotation_seq` 是用户内信号序号，供 §五文案挑选做 `rotation_seq % N`
     确定性轮转；UUID 主键不能取模，故不复用 `id`。
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    Index,
    Integer,
    String,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.session import Base


class CareSignal(Base):
    """一条情绪信号（检测 → 规则判定 → 代发/跳过 → 终态）的完整生命周期。

    `hidden` 消息机制与本表无关：本表只记信号，代发出去的隐藏消息仍落在
    `chat_messages`（`hidden=true`），Agent 上下文由 checkpointer 提供。
    """

    __tablename__ = "care_signals"
    __table_args__ = (
        # 同一用户 + 同一内容 + 同一检测来源只留一条信号（去重硬约束）。
        Index(
            "uq_care_signals_user_content_source",
            "user_id",
            "content_id",
            "source",
            unique=True,
        ),
    )

    id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), primary_key=True, server_default=text("gen_random_uuid()")
    )
    user_id: Mapped[str] = mapped_column(UUID(as_uuid=False), index=True)
    # 该用户的第几条信号（1 起），插入时取 `count(*) WHERE user_id=?` + 1。
    # 设计稿 §五的 `signal.id % N` 在 UUID 主键下无法取模，确定性轮转改用本列。
    rotation_seq: Mapped[int] = mapped_column(Integer, nullable=False)
    # 用 String 而非 UUID：信号层的内容锚点可能是语音/附件 ref，不保证是合法 UUID。
    content_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    source: Mapped[str] = mapped_column(String(32), nullable=False)
    detected_label: Mapped[str] = mapped_column(String(32), nullable=False)
    confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    # 原文锚点（不存整段语音转写；仅存可回溯的引用）。
    text_ref: Mapped[str | None] = mapped_column(String(512), nullable=True)
    crisis_level: Mapped[str] = mapped_column(
        String(16), nullable=False, default="none", server_default=text("'none'")
    )
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="NEW", server_default=text("'NEW'")
    )
    decision: Mapped[str | None] = mapped_column(String(32), nullable=True)
    skip_reason: Mapped[str | None] = mapped_column(String(128), nullable=True)
    retry_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    rollback_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    fallback_sent: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    terminal_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class CareFallbackCooldown(Base):
    """用户级兜底话术冷却：一行 = 一个用户上次发兜底陪伴话术的时间。

    近 3 天 FAILED≥2 才考虑兜底；`last_fallback_at` 未满 3 天则整条跳过，
    防止 agent 持续失败时反复骚扰用户。
    """

    __tablename__ = "care_fallback_cooldown"

    user_id: Mapped[str] = mapped_column(UUID(as_uuid=False), primary_key=True)
    last_fallback_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


__all__ = ["CareFallbackCooldown", "CareSignal"]
