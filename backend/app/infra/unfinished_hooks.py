"""L0 UnfinishedHookPort adapter: PostgreSQL-backed per-user unfinished hooks ledger."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Literal

from fastapi import Depends
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.db.models import ChatUnfinishedHook
from app.db.session import get_db
from app.domain.chat.unfinished_hooks import (
    MAX_HOOK_SUMMARY_LEN,
    HookTurnInput,
    UnfinishedHookItem,
    build_hook_dedupe_key,
    extract_turn_hook_plan,
    hooks_are_duplicates,
)
from app.ports.unfinished_hooks import UnfinishedHookPort


def _row_to_item(row: ChatUnfinishedHook) -> UnfinishedHookItem:
    return UnfinishedHookItem(
        id=str(row.id),
        user_id=str(row.user_id),
        conversation_id=str(row.conversation_id) if row.conversation_id else None,
        kind=row.kind,  # type: ignore[arg-type]
        owner=row.owner,  # type: ignore[arg-type]
        status=row.status,  # type: ignore[arg-type]
        summary=str(row.summary or "").strip()[:MAX_HOOK_SUMMARY_LEN],
        target=str(row.target).strip() if row.target else None,
        due_date=row.due_date,
        dedupe_key=str(row.dedupe_key or ""),
        evidence_source=row.evidence_source,  # type: ignore[arg-type]
        evidence_text=str(row.evidence_text or ""),
        source_user_message_id=str(row.source_user_message_id) if row.source_user_message_id else None,
        source_reply_message_id=str(row.source_reply_message_id) if row.source_reply_message_id else None,
        mention_count=int(row.mention_count or 1),
        close_reason=str(row.close_reason).strip() if row.close_reason else None,
        closed_at=row.closed_at,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


class DbUnfinishedHookAdapter:
    """Persistence-backed UnfinishedHookPort strictly isolated by ``user_id``."""

    def __init__(self, db: Session) -> None:
        self._db = db

    def list_hooks(
        self,
        user_id: str,
        *,
        include_closed: bool = False,
    ) -> list[UnfinishedHookItem]:
        stmt = select(ChatUnfinishedHook).where(ChatUnfinishedHook.user_id == user_id)
        if not include_closed:
            stmt = stmt.where(ChatUnfinishedHook.status == "open")
        stmt = stmt.order_by(
            ChatUnfinishedHook.due_date.asc().nullslast(),
            ChatUnfinishedHook.updated_at.desc(),
            ChatUnfinishedHook.id.asc(),
        )
        with self._db.begin_nested():
            rows = self._db.execute(stmt).scalars().all()
        return [_row_to_item(r) for r in rows]

    def apply_turn(
        self,
        user_id: str,
        conversation_id: str | None,
        turn: HookTurnInput,
    ) -> list[UnfinishedHookItem]:
        """Atomically apply closures, reschedules, and deduplicated new hooks for ``user_id``."""
        try:
            self._db.execute(
                text("SELECT pg_advisory_xact_lock(hashtext('chat_unfinished_hooks'), hashtext(:uid))"),
                {"uid": user_id},
            )
            open_rows = list(
                self._db.execute(
                    select(ChatUnfinishedHook)
                    .where(
                        ChatUnfinishedHook.user_id == user_id,
                        ChatUnfinishedHook.status == "open",
                    )
                    .order_by(
                        ChatUnfinishedHook.due_date.asc().nullslast(),
                        ChatUnfinishedHook.updated_at.desc(),
                        ChatUnfinishedHook.id.asc(),
                    )
                    .execution_options(populate_existing=True)
                )
                .scalars()
                .all()
            )
            open_items = [_row_to_item(r) for r in open_rows]
            plan = extract_turn_hook_plan(open_items, turn)
            if not plan.closures and not plan.reschedules and not plan.candidates:
                self._db.commit()
                return open_items

            now = datetime.now(UTC)
            row_by_id = {str(r.id): r for r in open_rows}

            # 1) Close matched open hooks on explicit completion / cancellation evidence.
            for closure in plan.closures:
                row = row_by_id.get(closure.hook_id)
                if row is None or row.status != "open":
                    continue
                row.status = closure.status
                row.close_reason = closure.reason[:120]
                row.closed_at = now
                row.updated_at = now

            # 2) Reschedule matched open hooks in place without duplicating.
            for resched in plan.reschedules:
                row = row_by_id.get(resched.hook_id)
                if row is None or row.status != "open":
                    continue
                row.due_date = resched.due_date
                row.dedupe_key = build_hook_dedupe_key(row.summary, row.target, row.due_date)
                row.evidence_text = resched.evidence_text[:240]
                row.mention_count = int(row.mention_count or 1) + 1
                row.updated_at = now

            # Flush status/dedupe_key mutations before checking remaining open rows for dedup.
            self._db.flush()
            active_rows = [r for r in open_rows if r.status == "open"]

            # 3) Upsert / deduplicate new candidates against remaining open hooks.
            for cand in plan.candidates:
                matched_row: ChatUnfinishedHook | None = None
                for row in active_rows:
                    if hooks_are_duplicates(_row_to_item(row), cand):
                        matched_row = row
                        break

                if matched_row is not None:
                    if cand.kind == "assistant_followup" and matched_row.kind != "assistant_followup":
                        matched_row.kind = cand.kind
                        matched_row.owner = cand.owner
                    if matched_row.due_date is None and cand.due_date is not None:
                        matched_row.due_date = cand.due_date
                    if matched_row.target is None and cand.target is not None:
                        matched_row.target = cand.target
                    matched_row.dedupe_key = build_hook_dedupe_key(
                        matched_row.summary, matched_row.target, matched_row.due_date
                    )
                    if matched_row.evidence_source != cand.evidence_source:
                        matched_row.evidence_source = "both"
                    if len(cand.evidence_text) > len(matched_row.evidence_text or ""):
                        matched_row.evidence_text = cand.evidence_text[:240]
                    matched_row.mention_count = int(matched_row.mention_count or 1) + 1
                    matched_row.updated_at = now
                else:
                    new_row = ChatUnfinishedHook(
                        user_id=user_id,
                        conversation_id=conversation_id,
                        kind=cand.kind,
                        owner=cand.owner,
                        status="open",
                        summary=cand.summary[:MAX_HOOK_SUMMARY_LEN],
                        target=cand.target[:40] if cand.target else None,
                        due_date=cand.due_date,
                        dedupe_key=cand.dedupe_key,
                        evidence_source=cand.evidence_source,
                        evidence_text=cand.evidence_text[:240],
                        source_user_message_id=turn.user_message_id,
                        source_reply_message_id=turn.reply_message_id,
                        mention_count=1,
                        created_at=now,
                        updated_at=now,
                    )
                    self._db.add(new_row)
                    self._db.flush()
                    active_rows.append(new_row)

            self._db.commit()
            return self.list_hooks(user_id, include_closed=False)
        except Exception:
            self._db.rollback()
            raise

    def close_hook(
        self,
        user_id: str,
        hook_id: str,
        *,
        status: Literal["completed", "cancelled"],
        reason: str | None = None,
    ) -> UnfinishedHookItem | None:
        """Close one user-owned hook by ID; returns ``None`` if not found or owned by another user."""
        try:
            normalized = str(uuid.UUID(str(hook_id)))
        except (ValueError, AttributeError, TypeError):
            return None
        try:
            row = self._db.execute(
                select(ChatUnfinishedHook)
                .where(
                    ChatUnfinishedHook.id == normalized,
                    ChatUnfinishedHook.user_id == user_id,
                )
                .with_for_update()
            ).scalar_one_or_none()
            if row is None:
                self._db.commit()
                return None
            now = datetime.now(UTC)
            row.status = status
            if reason is not None and reason.strip():
                row.close_reason = reason.strip()[:120]
            row.closed_at = now
            row.updated_at = now
            self._db.commit()
            self._db.refresh(row)
            return _row_to_item(row)
        except Exception:
            self._db.rollback()
            raise


def get_unfinished_hook_port(db: Session = Depends(get_db)) -> UnfinishedHookPort:
    return DbUnfinishedHookAdapter(db)


__all__ = ["DbUnfinishedHookAdapter", "get_unfinished_hook_port"]
