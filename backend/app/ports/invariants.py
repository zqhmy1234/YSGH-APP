"""L2 InvariantsPort protocol: user-confirmed addressing, promises, taboos, and relationship years."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from app.domain.persona.invariants import InvariantsSnapshot, InvariantsUpdate


@runtime_checkable
class InvariantsPort(Protocol):
    def snapshot(self, user_id: str) -> InvariantsSnapshot: ...

    def update(
        self,
        user_id: str,
        patch: InvariantsUpdate,
        *,
        fields_set: frozenset[str] | None = None,
    ) -> InvariantsSnapshot: ...


__all__ = ["InvariantsPort"]
