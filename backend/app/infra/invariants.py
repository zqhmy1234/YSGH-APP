"""L0 InvariantsPort adapter: reads user_context_invariants, profile_sensitive, and consent-gated persons.kin_term."""

from __future__ import annotations

import logging

from fastapi import Depends
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.db.models import Person, ProfileSensitive, UserContextInvariants
from app.db.session import get_db
from app.domain.persona.invariants import (
    SENSITIVE_TABOO_DISPOSITIONS,
    InvariantsSnapshot,
    InvariantsUpdate,
    apply_invariants_update,
    invariants_snapshot_from_sources,
    validate_invariants_budget,
)
from app.domain.trust.consent_gate import evaluate
from app.infra.consent import DbConsentAdapter
from app.infra.query_helpers import alive_clause
from app.ports.invariants import InvariantsPort

logger = logging.getLogger("yishu.infra.invariants")


class DbInvariantsAdapter:
    """Persistence-backed InvariantsPort scoped strictly to a single user_id."""

    def __init__(self, db: Session) -> None:
        self._db = db

    def _personalization_granted(self, user_id: str) -> bool:
        decision = evaluate(DbConsentAdapter(self._db), user_id, "personalization")
        return not (decision.enforced and not decision.granted)

    def _sensitive_taboos(
        self, user_id: str, *, personalization_granted: bool | None = None
    ) -> list[str]:
        allowed = (
            self._personalization_granted(user_id)
            if personalization_granted is None
            else personalization_granted
        )
        if not allowed:
            return []
        rows = (
            self._db.execute(
                select(ProfileSensitive)
                .where(
                    ProfileSensitive.user_id == user_id,
                    ProfileSensitive.disposition.in_(tuple(SENSITIVE_TABOO_DISPOSITIONS)),
                )
                .order_by(ProfileSensitive.locked.desc(), ProfileSensitive.updated_at.desc())
            )
            .scalars()
            .all()
        )
        topics: list[str] = []
        for row in rows:
            try:
                topic = row.topic
            except Exception:  # noqa: BLE001 —— 单条密文不可解不阻断对话
                logger.warning("profile_sensitive decrypt failed for invariants user=%s id=%s", user_id, row.id)
                continue
            if topic:
                topics.append(topic)
        return topics

    def _person_kin_terms(
        self, user_id: str, *, personalization_granted: bool | None = None
    ) -> list[tuple[str, str]]:
        allowed = (
            self._personalization_granted(user_id)
            if personalization_granted is None
            else personalization_granted
        )
        if not allowed:
            return []
        rows = self._db.execute(
            select(Person.display_name, Person.kin_term)
            .where(
                Person.user_id == user_id,
                alive_clause(Person),
                Person.epistemic.in_(("user_confirmed", "imported")),
                Person.kin_term.isnot(None),
            )
            .order_by(Person.updated_at.desc(), Person.created_at.desc())
        ).all()
        return [(str(display_name), str(kin_term)) for display_name, kin_term in rows if kin_term]

    def snapshot(self, user_id: str) -> InvariantsSnapshot:
        row = self._db.execute(
            select(UserContextInvariants).where(UserContextInvariants.user_id == user_id)
        ).scalar_one_or_none()
        allowed = self._personalization_granted(user_id)
        return invariants_snapshot_from_sources(
            user_id,
            row,
            person_kin_terms=self._person_kin_terms(user_id, personalization_granted=allowed),
            sensitive_topics=self._sensitive_taboos(user_id, personalization_granted=allowed),
        )

    def update(
        self,
        user_id: str,
        patch: InvariantsUpdate,
        *,
        fields_set: frozenset[str] | None = None,
    ) -> InvariantsSnapshot:
        try:
            # 原子建行 + 行级锁：并发首次 PATCH 不撞主键，并发更新串行递增 version。
            row: UserContextInvariants | None = None
            for _ in range(2):
                self._db.execute(
                    pg_insert(UserContextInvariants)
                    .values(user_id=user_id)
                    .on_conflict_do_nothing(index_elements=[UserContextInvariants.user_id])
                )
                row = self._db.execute(
                    select(UserContextInvariants)
                    .where(UserContextInvariants.user_id == user_id)
                    .with_for_update()
                    .execution_options(populate_existing=True)
                ).scalar_one_or_none()
                if row is not None:
                    break
            if row is None:
                raise RuntimeError(f"failed to lock user_context_invariants row for user={user_id}")

            allowed = self._personalization_granted(user_id)
            person_kin_terms = self._person_kin_terms(user_id, personalization_granted=allowed)
            sensitive_topics = self._sensitive_taboos(user_id, personalization_granted=allowed)

            apply_invariants_update(row, patch, fields_set=fields_set)
            merged = invariants_snapshot_from_sources(
                user_id,
                row,
                person_kin_terms=person_kin_terms,
                sensitive_topics=sensitive_topics,
            )
            validate_invariants_budget(
                address_user=merged.address_user,
                address_people=merged.address_people,
                promises=merged.promises,
                taboos=merged.taboos,
                relationship_years=merged.relationship_years,
            )
            self._db.commit()
            self._db.refresh(row)
        except Exception:
            self._db.rollback()
            raise
        return invariants_snapshot_from_sources(
            user_id,
            row,
            person_kin_terms=person_kin_terms,
            sensitive_topics=sensitive_topics,
        )


def get_invariants_port(db: Session = Depends(get_db)) -> InvariantsPort:
    return DbInvariantsAdapter(db)


__all__ = ["DbInvariantsAdapter", "get_invariants_port"]
