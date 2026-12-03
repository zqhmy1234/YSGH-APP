"""L0 ChatStatePort adapter: PostgreSQL-backed overwritable state pointer with monotonic concurrency guard."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import Depends
from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.db.models import ChatMessage, ChatStatePointer
from app.db.session import get_db
from app.domain.chat.state_pointer import (
    ChatStatePointerSnapshot,
    StatePointerTurnInput,
    compute_next_state_pointer,
    empty_state_pointer,
    project_state_pointer_fields,
)
from app.ports.chat_state import ChatStatePort


def _row_to_snapshot(row: ChatStatePointer) -> ChatStatePointerSnapshot:
    raw_items = [
        str(item).strip()
        for item in (row.unanswered_items or ())
        if isinstance(item, str) and str(item).strip()
    ]
    topic, tone, items = project_state_pointer_fields(
        row.current_topic, row.emotional_tone, raw_items
    )
    return ChatStatePointerSnapshot(
        user_id=str(row.user_id),
        conversation_id=str(row.conversation_id),
        current_topic=topic,
        emotional_tone=tone,
        unanswered_items=items,
        last_user_message_id=str(row.last_user_message_id) if row.last_user_message_id else None,
        last_reply_message_id=str(row.last_reply_message_id) if row.last_reply_message_id else None,
        last_turn_seq=int(row.last_turn_seq or 0),
        last_turn_at=row.last_turn_at,
        version=int(row.version or 0),
        updated_at=row.updated_at,
        source="conversation" if int(row.version or 0) > 0 else "empty",
    )


class DbChatStateAdapter:
    """Persistence-backed ChatStatePort strictly isolated by ``(user_id, conversation_id)``."""

    def __init__(self, db: Session) -> None:
        self._db = db

    def next_turn_seq(self) -> int:
        # SAVEPOINT isolates sequence failures so PostgreSQL never aborts the outer chat transaction.
        with self._db.begin_nested():
            value = self._db.execute(text("SELECT nextval('chat_state_turn_seq')")).scalar_one()
        return int(value)

    def get(self, user_id: str, conversation_id: str) -> ChatStatePointerSnapshot:
        with self._db.begin_nested():
            row = self._db.execute(
                select(ChatStatePointer).where(
                    ChatStatePointer.user_id == user_id,
                    ChatStatePointer.conversation_id == conversation_id,
                )
            ).scalar_one_or_none()
        if row is None or int(row.version or 0) <= 0:
            return empty_state_pointer(user_id, conversation_id)
        return _row_to_snapshot(row)

    def get_primary(self, user_id: str) -> ChatStatePointerSnapshot:
        """Return the primary conversation's state pointer (honest empty snapshot for new/legacy accounts)."""
        with self._db.begin_nested():
            primary_conv = self._db.execute(
                select(ChatMessage.conversation_id)
                .where(ChatMessage.user_id == user_id)
                .order_by(ChatMessage.created_at.asc(), ChatMessage.id.asc())
                .limit(1)
            ).scalar_one_or_none()
        if primary_conv is not None:
            return self.get(user_id, str(primary_conv))
        with self._db.begin_nested():
            latest_row = self._db.execute(
                select(ChatStatePointer)
                .where(ChatStatePointer.user_id == user_id, ChatStatePointer.version > 0)
                .order_by(ChatStatePointer.updated_at.desc())
                .limit(1)
            ).scalar_one_or_none()
        if latest_row is None:
            return empty_state_pointer(user_id, None)
        return _row_to_snapshot(latest_row)

    def record_turn(
        self,
        user_id: str,
        conversation_id: str,
        turn: StatePointerTurnInput,
    ) -> ChatStatePointerSnapshot:
        """Atomically overwrite the pointer if ``turn.turn_seq`` is strictly newer than stored watermark.

        Concurrent or retried requests that started earlier (smaller ``turn_seq``)
        cannot regress the pointer back to an older state: they return the fresher
        committed snapshot untouched.
        """
        effective_seq = turn.turn_seq if turn.turn_seq > 0 else self.next_turn_seq()
        effective_turn = (
            turn
            if turn.turn_seq == effective_seq and turn.turn_at is not None
            else turn.model_copy(
                update={
                    "turn_seq": effective_seq,
                    "turn_at": turn.turn_at or datetime.now(UTC),
                }
            )
        )
        try:
            row: ChatStatePointer | None = None
            for _ in range(2):
                self._db.execute(
                    pg_insert(ChatStatePointer)
                    .values(user_id=user_id, conversation_id=conversation_id)
                    .on_conflict_do_nothing(
                        index_elements=[
                            ChatStatePointer.user_id,
                            ChatStatePointer.conversation_id,
                        ]
                    )
                )
                row = self._db.execute(
                    select(ChatStatePointer)
                    .where(
                        ChatStatePointer.user_id == user_id,
                        ChatStatePointer.conversation_id == conversation_id,
                    )
                    .with_for_update()
                    .execution_options(populate_existing=True)
                ).scalar_one_or_none()
                if row is not None:
                    break
            if row is None:
                raise RuntimeError(
                    f"failed to lock chat_state_pointers row for user={user_id} conv={conversation_id}"
                )

            # Monotonic concurrency/retry guard: stale turn must NEVER overwrite fresher pointer.
            if effective_seq <= int(row.last_turn_seq or 0):
                self._db.commit()
                return _row_to_snapshot(row)

            previous = _row_to_snapshot(row) if int(row.version or 0) > 0 else None
            nxt = compute_next_state_pointer(
                previous,
                effective_turn,
                user_id=user_id,
                conversation_id=conversation_id,
            )
            row.current_topic = nxt.current_topic
            row.emotional_tone = nxt.emotional_tone
            row.unanswered_items = list(nxt.unanswered_items)
            row.last_user_message_id = nxt.last_user_message_id
            row.last_reply_message_id = nxt.last_reply_message_id
            row.last_turn_seq = effective_seq
            row.last_turn_at = effective_turn.turn_at
            row.version = int(row.version or 0) + 1
            row.updated_at = datetime.now(UTC)
            self._db.commit()
            self._db.refresh(row)
            return _row_to_snapshot(row)
        except Exception:
            self._db.rollback()
            raise


def get_chat_state_port(db: Session = Depends(get_db)) -> ChatStatePort:
    return DbChatStateAdapter(db)


__all__ = ["DbChatStateAdapter", "get_chat_state_port"]
