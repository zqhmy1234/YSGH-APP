"""C-10: chat_unfinished_hooks — per-user cross-day unfinished hooks ledger."""

from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import BigInteger, Boolean, Date, DateTime, ForeignKey, Index, Integer, String, func, text
from sqlalchemy.dialects.postgresql import ARRAY, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.session import Base


class ChatUnfinishedHook(Base):
    """One cross-day open loop per user (user_todo / assistant_followup / pending_outcome)."""

    __tablename__ = "chat_unfinished_hooks"
    __table_args__ = (
        Index(
            "ix_chat_unfinished_hooks_user_status_due",
            "user_id",
            "status",
            "due_date",
            "updated_at",
        ),
        Index(
            "uq_chat_unfinished_hooks_user_open_dedupe",
            "user_id",
            "dedupe_key",
            unique=True,
            postgresql_where=text("status = 'open'"),
        ),
    )

    id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), primary_key=True, server_default=text("gen_random_uuid()")
    )
    user_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    conversation_id: Mapped[str | None] = mapped_column(UUID(as_uuid=False), nullable=True)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    owner: Mapped[str] = mapped_column(String(24), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="open", server_default=text("'open'"))
    summary: Mapped[str] = mapped_column(String(80), nullable=False)
    target: Mapped[str | None] = mapped_column(String(40), nullable=True)
    due_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    dedupe_key: Mapped[str] = mapped_column(String(128), nullable=False)
    evidence_source: Mapped[str] = mapped_column(String(24), nullable=False)
    evidence_text: Mapped[str] = mapped_column(String(240), nullable=False)
    source_user_message_id: Mapped[str | None] = mapped_column(UUID(as_uuid=False), nullable=True)
    source_reply_message_id: Mapped[str | None] = mapped_column(UUID(as_uuid=False), nullable=True)
    last_turn_seq: Mapped[int | None] = mapped_column(BigInteger)
    last_turn_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    previous_due_dates: Mapped[list[date] | None] = mapped_column(ARRAY(Date))
    previous_dedupe_keys: Mapped[list[str] | None] = mapped_column(ARRAY(String(128)))
    match_only: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    user_edited: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("false"))
    user_edited_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default=text("1"))
    mention_count: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default=text("1"))
    close_reason: Mapped[str | None] = mapped_column(String(120), nullable=True)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


__all__ = ["ChatUnfinishedHook"]
