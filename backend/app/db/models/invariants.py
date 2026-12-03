"""C-11: user_context_invariants — user-confirmed addressing, promises, taboos, and relationship years."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, func, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.session import Base


class UserContextInvariants(Base):
    """Per-user confirmed context invariants injected permanently on every turn."""

    __tablename__ = "user_context_invariants"

    user_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    address_user: Mapped[str | None] = mapped_column(String(80), nullable=True)
    address_people: Mapped[list] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    promises: Mapped[list] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    # 沿用 profile_sensitive 的字段级加密保护：库内只落 AES-GCM 密文列表（v1:...），不存明文。
    taboos_enc: Mapped[list] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    relationship_years: Mapped[str | None] = mapped_column(String(80), nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    @property
    def taboos(self) -> list[str]:
        from app.services.profile_sensitive_crypto import decrypt_topic

        out: list[str] = []
        for item in self.taboos_enc or ():
            if not isinstance(item, str) or not item:
                continue
            out.append(decrypt_topic(item))
        return out

    @taboos.setter
    def taboos(self, values: list[str] | tuple[str, ...]) -> None:
        from app.services.profile_sensitive_crypto import encrypt_topic

        encrypted: list[str] = []
        for raw in values or ():
            cleaned = str(raw or "").strip()
            if not cleaned:
                continue
            cipher, _ = encrypt_topic(cleaned)
            encrypted.append(cipher)
        self.taboos_enc = encrypted


__all__ = ["UserContextInvariants"]
