"""L2 ChatStatePort contract for C-12 overwritable conversation state pointer."""

from __future__ import annotations

from typing import Protocol

from app.domain.chat.state_pointer import ChatStatePointerSnapshot, StatePointerTurnInput


class ChatStatePort(Protocol):
    def next_turn_seq(self) -> int: ...

    def get(self, user_id: str, conversation_id: str) -> ChatStatePointerSnapshot: ...

    def get_primary(self, user_id: str) -> ChatStatePointerSnapshot: ...

    def record_turn(
        self,
        user_id: str,
        conversation_id: str,
        turn: StatePointerTurnInput,
    ) -> ChatStatePointerSnapshot: ...


__all__ = ["ChatStatePort"]
