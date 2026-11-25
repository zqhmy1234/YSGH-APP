"""B5-03 person rules: user-confirmed rows only, soft delete closes content links.

No AI inference and no automatic NER: a person exists only after an explicit user
or import action. The idempotency key is not a new column; the natural key
``(user_id, name_norm)`` is idempotent for the same display name, which is what a
retried create needs.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models.person import ContentPerson, Person
from app.domain.person.name_norm import RELATIONS, normalize_name, valid_relation
from app.infra.query_helpers import alive_clause
from app.ports.person_relations import (
    validate_closeness,
    validate_exchange,
    validate_origin,
    validate_phase_events,
    validate_phase_state,
    validate_side,
    validate_type_label,
)

# Backwards-compatible alias for callers that imported the old local helper.
name_norm = normalize_name

Epistemic = Literal["user_confirmed", "imported"]
ALLOWED_EPISTEMIC: frozenset[str] = frozenset({"user_confirmed", "imported"})


class PersonRuleError(ValueError):
    """A request would create an AI-inferred or invalid person."""


def validate_epistemic(epistemic: str) -> Epistemic:
    if epistemic not in ALLOWED_EPISTEMIC:
        raise PersonRuleError(f"epistemic must be user_confirmed|imported, got {epistemic!r}")
    return epistemic  # type: ignore[return-value]


def _validate_six_dimensions(
    *,
    origin: str,
    type_label: list[str],
    closeness: int | None,
    side: str,
    exchange: dict | None,
    phase_state: dict | None,
    phase_events: list[dict],
) -> None:
    """写前调用 T01 纯校验；取值域/上限单一真源在 ports/person_relations。"""
    if not validate_origin(origin):
        raise PersonRuleError(f"invalid origin: {origin!r}")
    if not validate_side(side):
        raise PersonRuleError(f"invalid side: {side!r}")
    if not validate_type_label(type_label):
        raise PersonRuleError("invalid type_label (max 10 non-empty strings)")
    if not validate_closeness(closeness):
        raise PersonRuleError("closeness must be 0..9 or null")
    if not validate_exchange(exchange):
        raise PersonRuleError("invalid exchange (4 axes 0..4, optional constraints)")
    state = phase_state.get("state") if isinstance(phase_state, dict) else None
    if not validate_phase_state(origin, state):
        raise PersonRuleError(f"invalid phase_state {state!r} for origin {origin!r}")
    if not validate_phase_events(phase_events):
        raise PersonRuleError("invalid phase_events (7-value types, max 50, note max 200)")


def create_person(
    db: Session,
    *,
    user_id: str,
    display_name: str,
    idempotency_key: str,
    relation: str = "other",
    birth_date=None,
    notes: str = "",
    source: str = "user",
    epistemic: str = "user_confirmed",
    kin_term: str | None = None,
    origin: str = "other_unknown",
    type_label: list[str] | None = None,
    closeness: int | None = None,
    closeness_overridden: bool = False,
    generation_delta: int = 0,
    rank: str | None = None,
    side: str = "na",
    exchange: dict | None = None,
    phase_state: dict | None = None,
    phase_events: list[dict] | None = None,
    valid_from: date | None = None,
    valid_to: date | None = None,
) -> Person:
    """Create or return an existing same-name person; never infer a new one."""
    if not idempotency_key:
        raise PersonRuleError("idempotency_key is required")
    normalized = name_norm(display_name)
    if not normalized:
        raise PersonRuleError("display_name is required")
    validate_epistemic(epistemic)
    normalized_relation = (relation or "other").strip() or "other"
    if not valid_relation(normalized_relation):
        raise PersonRuleError(f"relation must be one of {sorted(RELATIONS)}")
    labels = list(type_label or [])
    events = list(phase_events or [])
    _validate_six_dimensions(
        origin=origin,
        type_label=labels,
        closeness=closeness,
        side=side,
        exchange=exchange,
        phase_state=phase_state,
        phase_events=events,
    )
    existing = db.execute(
        select(Person).where(
            Person.user_id == user_id,
            Person.name_norm == normalized,
            alive_clause(Person),
        )
    ).scalar_one_or_none()
    if existing is not None:
        return existing
    row = Person(
        user_id=user_id,
        display_name=display_name.strip(),
        name_norm=normalized,
        relation=normalized_relation,
        birth_date=birth_date,
        notes=notes or "",
        source=source or "user",
        confidence=1.0,
        epistemic=epistemic,
        kin_term=kin_term,
        origin=origin,
        type_label=labels,
        closeness=closeness,
        closeness_overridden=bool(closeness_overridden),
        generation_delta=generation_delta,
        rank=rank,
        side=side,
        exchange=exchange,
        phase_state=phase_state,
        phase_events=events,
        valid_from=valid_from,
        valid_to=valid_to,
    )
    db.add(row)
    db.flush()
    return row


def list_persons(db: Session, user_id: str, *, limit: int = 50) -> list[Person]:
    return list(
        db.execute(
            select(Person)
            .where(Person.user_id == user_id, alive_clause(Person))
            .order_by(Person.created_at.desc())
            .limit(max(1, min(limit, 100)))
        ).scalars()
    )


def soft_delete_person(db: Session, *, user_id: str, person_id: str) -> bool:
    """Soft-delete the person and close every active content relation."""
    row = db.execute(
        select(Person).where(Person.id == person_id, Person.user_id == user_id, alive_clause(Person))
    ).scalar_one_or_none()
    if row is None:
        return False
    now = datetime.now(UTC)
    row.deleted_at = now
    for link in db.execute(
        select(ContentPerson).where(ContentPerson.person_id == person_id, ContentPerson.valid_to.is_(None))
    ).scalars():
        link.valid_to = now
    db.flush()
    return True


__all__ = [
    "ALLOWED_EPISTEMIC",
    "PersonRuleError",
    "create_person",
    "list_persons",
    "name_norm",
    "soft_delete_person",
    "validate_epistemic",
]
