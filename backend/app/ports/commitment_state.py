"""L2 CommitmentStatePort contract for C-09 user-editable commitment state layer."""

from __future__ import annotations

from typing import Protocol

from app.domain.chat.commitment_state import CommitmentStateSnapshot, CommitmentStateUpdate


class CommitmentStatePort(Protocol):
    def get(self, user_id: str) -> CommitmentStateSnapshot: ...

    def update(
        self,
        user_id: str,
        patch: CommitmentStateUpdate,
        *,
        fields_set: frozenset[str] | None = None,
    ) -> CommitmentStateSnapshot: ...


__all__ = ["CommitmentStatePort"]
