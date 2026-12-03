"""C-12: chat_state_pointers — overwritable per-(user, conversation) state pointer."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, DateTime, ForeignKey, Index, Integer, Sequence, String, func, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.session import Base

CHAT_STATE_TURN_SEQ = Sequence("chat_state_turn_seq", metadata=Base.metadata, start=1, increment=1)


class ChatStatePointer(Base):
    """One overwritable state record per ``(user_id, conversation_id)``."""

    __tablename__ = "chat_state_pointers"
    __table_args__ = (
        Index("ix_chat_state_pointers_user_updated", "user_id", "updated_at"),
    )

    user_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    conversation_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), primary_key=True
    )
    current_topic: Mapped[str | None] = mapped_column(String(120), nullable=True)
    emotional_tone: Mapped[str | None] = mapped_column(String(64), nullable=True)
    unanswered_items: Mapped[list] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    last_user_message_id: Mapped[str | None] = mapped_column(UUID(as_uuid=False), nullable=True)
    last_reply_message_id: Mapped[str | None] = mapped_column(UUID(as_uuid=False), nullable=True)
    last_turn_seq: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default=text("0")
    )
    last_turn_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


__all__ = ["CHAT_STATE_TURN_SEQ", "ChatStatePointer"]
