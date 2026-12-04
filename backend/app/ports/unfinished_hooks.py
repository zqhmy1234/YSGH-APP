"""L2 UnfinishedHookPort contract for C-10 cross-day unfinished hooks ledger."""

from __future__ import annotations

from typing import Literal, Protocol

from app.domain.chat.unfinished_hooks import HookTurnInput, UnfinishedHookItem


class UnfinishedHookPort(Protocol):
    def list_hooks(
        self,
        user_id: str,
        *,
        include_closed: bool = False,
    ) -> list[UnfinishedHookItem]: ...

    def apply_turn(
        self,
        user_id: str,
        conversation_id: str | None,
        turn: HookTurnInput,
    ) -> list[UnfinishedHookItem]: ...

    def close_hook(
        self,
        user_id: str,
        hook_id: str,
        *,
        status: Literal["completed", "cancelled"],
        reason: str | None = None,
    ) -> UnfinishedHookItem | None: ...


__all__ = ["UnfinishedHookPort"]
