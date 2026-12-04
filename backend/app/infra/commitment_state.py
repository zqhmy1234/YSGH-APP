"""L0 CommitmentStatePort adapter: PostgreSQL-backed per-user editable commitment state."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import Depends
from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.db.models import ChatCommitmentState
from app.db.session import get_db
from app.domain.chat.commitment_state import (
    CommitmentStateSnapshot,
    CommitmentStateUpdate,
    empty_commitment_state,
    normalize_agreements,
    normalize_status_note,
)
from app.ports.commitment_state import CommitmentStatePort


def _as_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def _db_clock_timestamp(db: Session) -> datetime:
    raw = db.execute(text("SELECT clock_timestamp()")).scalar_one()
    if isinstance(raw, datetime):
        return _as_utc(raw) or datetime.now(UTC)
    return datetime.now(UTC)


def _row_to_snapshot(row: ChatCommitmentState) -> CommitmentStateSnapshot:
    agreements = normalize_agreements(row.agreements or ())
    status_note = normalize_status_note(row.status_note)
    version = int(row.version or 0)
    return CommitmentStateSnapshot(
        user_id=str(row.user_id),
        agreements=agreements,
        status_note=status_note,
        version=version,
        user_edited_at=row.user_edited_at,
        updated_at=row.updated_at,
        source="user" if version > 0 else "empty",
    )


class DbCommitmentStateAdapter:
    """Persistence-backed CommitmentStatePort strictly isolated by ``user_id``."""

    def __init__(self, db: Session) -> None:
        self._db = db

    def get(self, user_id: str) -> CommitmentStateSnapshot:
        with self._db.begin_nested():
            row = self._db.execute(
                select(ChatCommitmentState).where(ChatCommitmentState.user_id == user_id)
            ).scalar_one_or_none()
        if row is None or int(row.version or 0) <= 0:
            return empty_commitment_state(user_id)
        return _row_to_snapshot(row)

    def update(
        self,
        user_id: str,
        patch: CommitmentStateUpdate,
        *,
        fields_set: frozenset[str] | None = None,
    ) -> CommitmentStateSnapshot:
        """Atomically save user-confirmed agreements / status_note under a per-user transaction lock."""
        fields = fields_set if fields_set is not None else frozenset({"agreements", "status_note"})
        try:
            self._db.execute(
                text("SELECT pg_advisory_xact_lock(hashtext('chat_commitment_states'), hashtext(:uid))"),
                {"uid": user_id},
            )
            self._db.execute(
                pg_insert(ChatCommitmentState)
                .values(user_id=user_id, agreements=[], version=0)
                .on_conflict_do_nothing(index_elements=[ChatCommitmentState.user_id])
            )
            row = self._db.execute(
                select(ChatCommitmentState)
                .where(ChatCommitmentState.user_id == user_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            ).scalar_one()

            now = _db_clock_timestamp(self._db)
            if "agreements" in fields:
                row.agreements = list(normalize_agreements(patch.agreements))
            if "status_note" in fields:
                row.status_note = normalize_status_note(patch.status_note)
            row.version = int(row.version or 0) + 1
            row.user_edited_at = now
            row.updated_at = now
            self._db.commit()
            self._db.refresh(row)
            return _row_to_snapshot(row)
        except Exception:
            self._db.rollback()
            raise


def get_commitment_state_port(db: Session = Depends(get_db)) -> CommitmentStatePort:
    return DbCommitmentStateAdapter(db)


__all__ = ["DbCommitmentStateAdapter", "get_commitment_state_port"]
