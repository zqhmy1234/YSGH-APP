"""L0 infrastructure adapter for PersonPort (L2 slice 8).

The L1 domain/person layer owns the business rules (epistemic validation,
name normalization, never infer a new person). This adapter binds the request
session and translates ORM rows into the L2 Person DTO — it does not reimplement
those rules.

Contract corrections vs §3.2: ``list`` had a cursor parameter that the real
query never supported (limit-only); removed rather than faking pagination.
"""
from __future__ import annotations

from fastapi import Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Person as PersonRow
from app.db.session import get_db
from app.domain.person import create_person, list_persons, soft_delete_person
from app.ports.person import Person, PersonPort
from app.services.query_helpers import alive_clause  # 结构棘轮：软删过滤走公共 helper


def _to_dto(row: PersonRow) -> Person:
    return Person(
        person_id=str(row.id),
        user_id=str(row.user_id),
        display_name=row.display_name,
        relation=row.relation,
        birth_date=row.birth_date,
        source=row.source,
        confidence=float(row.confidence),
        epistemic=row.epistemic,
    )


class DbPersonAdapter:
    """Persistence-backed PersonPort. Session-bound per request via DI."""

    def __init__(self, db: Session) -> None:
        self._db = db

    def get(self, user_id: str, person_id: str) -> Person | None:
        row = self._db.execute(
            select(PersonRow).where(
                PersonRow.id == person_id,
                PersonRow.user_id == user_id,
                alive_clause(PersonRow),
            )
        ).scalar_one_or_none()
        return _to_dto(row) if row is not None else None

    def list(self, user_id: str, *, limit: int = 50) -> list[Person]:
        return [_to_dto(row) for row in list_persons(self._db, user_id, limit=limit)]

    def create(
        self,
        user_id: str,
        *,
        display_name: str,
        idempotency_key: str,
        relation: str = "other",
        birth_date=None,
        notes: str = "",
        source: str = "user",
        epistemic: str = "user_confirmed",
    ) -> Person:
        # L1 规则（校验 epistemic / 名字规范化 / 不推断新人）保持单一真源
        row = create_person(
            self._db,
            user_id=user_id,
            display_name=display_name,
            idempotency_key=idempotency_key,
            relation=relation,
            birth_date=birth_date,
            notes=notes,
            source=source,
            epistemic=epistemic,
        )
        # B5-03：确认 person 后回填历史内容的显式名字关联。必须 savepoint 隔离：
        # 回填失败只回滚 savepoint，不能撤销刚 flush 的 Person（审判 P0）。
        # 这段需要 ORM row，属于 port 实现细节，L3 只认 DTO。
        import logging

        from app.domain.person.backfill import backfill_person_contents

        try:
            with self._db.begin_nested():
                backfill_person_contents(self._db, user_id, row)
        except Exception:  # noqa: BLE001
            logging.getLogger(__name__).warning(
                "B5-03 person backfill failed for person=%s", row.id, exc_info=True
            )
        return _to_dto(row)

    def soft_delete(self, user_id: str, person_id: str) -> bool:
        return soft_delete_person(self._db, user_id=user_id, person_id=person_id)


def get_person_port(db: Session = Depends(get_db)) -> PersonPort:
    """FastAPI dependency provider — binds the request session to the port."""
    return DbPersonAdapter(db)


__all__ = ["DbPersonAdapter", "get_person_port"]
