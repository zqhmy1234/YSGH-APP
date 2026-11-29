"""Agent profile DTO adapters: ORM row → wire DTO, kept out of the route file."""
from __future__ import annotations

from app.schemas.agent_digest import PersonAgentOut


def person_out(row) -> PersonAgentOut:
    """L2 契约 DTO：person_id 是 str（不再是 ORM 的 UUID 列 .id）。"""
    return PersonAgentOut(
        person_id=row.person_id,
        display_name=row.display_name,
        relation=row.relation,
        birth_date=row.birth_date,
        source=row.source,
        confidence=float(row.confidence or 1.0),
        kin_term=row.kin_term,
        origin=row.origin,
        type_label=list(row.type_label or []),
        closeness=row.closeness,
        closeness_overridden=row.closeness_overridden,
        generation_delta=row.generation_delta,
        rank=row.rank,
        side=row.side,
        exchange=row.exchange,
        phase_state=row.phase_state,
        phase_events=list(row.phase_events or []),
        valid_from=row.valid_from,
        valid_to=row.valid_to,
        effective_state=row.effective_state,
    )
