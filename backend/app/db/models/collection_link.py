"""C1 收藏↔记忆关联表（2026-11-27）：复合主键 + 双向 relationship。

为什么不用 knowledge_collections.related_memory_ids（JSON）：
  · 那个字段存旧整数 ID、无外键、无归属校验 —— 现行记忆 ID 是 m_<12hex>，传进去必挂
  · 新表两列都是外键，复合主键天然幂等（重复关联不会重复行）
  · 级联只删关联行（DB ON DELETE CASCADE），**不删任一侧主对象**
"""
from __future__ import annotations

from sqlalchemy import ForeignKey, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.session import Base


class CollectionMemoryLink(Base):
    """收藏与记忆的多对多关联（只存关联，不存摘要）。"""

    __tablename__ = "collection_memory_links"
    __table_args__ = (
        Index("ix_collection_memory_links_memory_id", "memory_id"),
    )

    collection_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("knowledge_collections.id", ondelete="CASCADE"),
        primary_key=True,
        # 配合两侧 relationship 的 passive_deletes=True：级联删关联行交给 DB，
        # ORM 不再先 SELECT 再逐条 DELETE（属主删除时少一次往返/竞态窗口）。
    )
    memory_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("memory_entries.entry_id", ondelete="CASCADE"),
        primary_key=True,
    )

    # 关联表自身**不声明** relationship：两侧主对象的 linked_* 走 secondary 导航；
    # 若这里再加多对一会与 secondary 重叠写同一 FK（SQLAlchemy SAWarning），
    # 且本端点只用 FK 直接查/写关联行，无需对象导航。
