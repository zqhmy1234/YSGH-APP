"""L0 infrastructure adapter for CrisisPort (L2 slice 5).

scan() is pure rule evaluation (no DB); record() persists the crisis event.
Both were previously split across domain/crisis/{scan,record}.py with DUPLICATE
CrisisSignal/CrisisRecord dataclasses. The L2 contract in ports/crisis.py is
now the single source of truth; this adapter implements the complete port.

Safety invariants (B7-04, never relax):
  - T2/T3 short-circuit before the agent; no LLM call, no role-card assembly.
  - The hotline number (RESOURCE_LINES) stays backend-only (G8).
  - record() failure returns record_status=failed — the safety reply still goes
    out; never claim a human was contacted (the table has no contacted column).
"""
from __future__ import annotations

from fastapi import Depends
from sqlalchemy.orm import Session

from app.db.models.crisis import CrisisEvent
from app.db.session import get_db
from app.domain.crisis.scan import RESOURCE_LINES
from app.domain.crisis.scan import scan as _scan_rules
from app.ports.crisis import CrisisPort, CrisisRecord, CrisisSignal


class DbCrisisAdapter:
    """Crisis evaluation + persistence behind one L2 port."""

    def __init__(self, db: Session) -> None:
        self._db = db

    def scan(self, text: str) -> CrisisSignal:
        return _scan_rules(text)

    def record(self, user_id: str, signal: CrisisSignal) -> CrisisRecord:
        if signal.level == "none":
            return CrisisRecord(level="none", record_status="not_applicable")
        try:
            self._db.add(
                CrisisEvent(
                    user_id=user_id,
                    level=signal.level,
                    trigger=signal.reason[:2000],
                    action="short_circuit",
                    record_status="recorded",
                    resource_given="\n".join(signal.resources)[:2000],
                    escalation_note="agent_not_called",
                )
            )
            self._db.commit()
        except Exception:  # noqa: BLE001 —— 安全回复优先，记录失败不阻断
            self._db.rollback()
            return CrisisRecord(
                level=signal.level,
                record_status="failed",
                escalation_note="db_write_failed",
            )
        return CrisisRecord(level=signal.level, record_status="recorded")


def get_crisis_port(db: Session = Depends(get_db)) -> CrisisPort:
    """FastAPI dependency provider — binds the request session to the port."""
    return DbCrisisAdapter(db)


__all__ = ["DbCrisisAdapter", "get_crisis_port", "RESOURCE_LINES"]
