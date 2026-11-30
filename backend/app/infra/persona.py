"""L0 PersonaPort adapter — user-owned relationship choices persistence.

数据访问（UserAIPersona 表读写）在此；业务规则（关系段落渲染）在 L3
api/rules/persona.py；数据模型（PersonaSnapshot/choices）在 L1 domain。
"""
from __future__ import annotations

from fastapi import Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import UserAIPersona
from app.db.session import get_db
from app.domain.persona import (
    PERSONA_CARDS,
    PersonaCard,
    PersonaSnapshot,
    PersonaUpdate,
    apply_update,
    snapshot_from_row,
)
from app.ports.persona import PersonaPort


class DbPersonaAdapter:
    """Persistence-backed PersonaPort. Session-bound per request via DI."""

    def __init__(self, db: Session) -> None:
        self._db = db

    def snapshot(self, user_id: str) -> PersonaSnapshot:
        row = self._db.execute(
            select(UserAIPersona).where(UserAIPersona.user_id == user_id)
        ).scalar_one_or_none()
        return snapshot_from_row(user_id, row)

    def update(self, user_id: str, patch: PersonaUpdate) -> PersonaSnapshot:
        row = self._db.get(UserAIPersona, user_id)
        if row is None:
            row = UserAIPersona(user_id=user_id)
            self._db.add(row)
        apply_update(row, patch, role_id=patch.role_id)
        self._db.commit()
        self._db.refresh(row)
        return snapshot_from_row(user_id, row)

    def cards(self) -> tuple[PersonaCard, ...]:
        # 只读静态目录：直接返回 domain 单一真源，不做复制/裁剪，行为与
        # 原先 L3 直接 import PERSONA_CARDS 完全一致。
        return PERSONA_CARDS


def get_persona_port(db: Session = Depends(get_db)) -> PersonaPort:
    return DbPersonaAdapter(db)


__all__ = ["DbPersonaAdapter", "get_persona_port"]
