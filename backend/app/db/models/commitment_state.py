"""C-09: chat_commitment_states — per-user editable mutual commitment state layer."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, func, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.session import Base


class ChatCommitmentState(Base):
    """User-confirmed mutual agreements and status note for C-09 commitment state layer.

    Boundary vs C-10 / C-11 / C-12:
      - C-11 (user_context_invariants): permanent addressing / standing promises / taboos / years.
      - C-12 (chat_state_pointers): ephemeral right-now topic / emotional tone / unanswered Q&A.
      - C-10 (chat_unfinished_hooks): individual cross-day todos / assistant followups / pending outcomes.
      - C-09 (chat_commitment_states): user-editable mutual agreements & status note; never overwritten
        by automatic chat extraction.
    """

    __tablename__ = "chat_commitment_states"

    user_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    agreements: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    status_note: Mapped[str | None] = mapped_column(String(120), nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))
    user_edited_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


__all__ = ["ChatCommitmentState"]
