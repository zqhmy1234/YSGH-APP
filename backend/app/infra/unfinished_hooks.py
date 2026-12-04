"""L0 UnfinishedHookPort adapter: PostgreSQL-backed per-user unfinished hooks ledger."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from typing import Literal

from fastapi import Depends
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.db.models import ChatUnfinishedHook
from app.db.session import get_db
from app.domain.chat import _hook_lexicons as lex
from app.domain.chat._hook_parsing import (
    MAX_HOOK_EVIDENCE_LEN,
    MAX_HOOK_TARGET_LEN,
    clean_one_line,
    matches_unmatched_closure,
)
from app.domain.chat.unfinished_hooks import (
    MAX_HOOK_SUMMARY_LEN,
    HookCandidate,
    HookKind,
    HookStatus,
    HookTurnInput,
    UnfinishedHookItem,
    build_hook_dedupe_key,
    extract_turn_hook_plan,
    hooks_are_duplicates,
)
from app.ports.unfinished_hooks import UnfinishedHookPort


def _as_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def _db_clock_timestamp(db: Session) -> datetime:
    """Timestamp manual actions with the same PostgreSQL clock used at request ingress."""
    raw = db.execute(text("SELECT clock_timestamp()")).scalar_one()
    if isinstance(raw, datetime):
        return _as_utc(raw) or datetime.now(UTC)
    return datetime.now(UTC)


def _already_applied(row: ChatUnfinishedHook, turn: HookTurnInput) -> bool:
    """Compare order for one hook. Legacy and manual rows fall back to their DB clocks."""
    if row.last_turn_seq and turn.turn_seq > 0:
        return turn.turn_seq <= row.last_turn_seq
    incoming_at = _as_utc(turn.turn_at)
    stored_at = _as_utc(row.last_turn_at or row.closed_at or row.updated_at)
    return incoming_at is not None and stored_at is not None and incoming_at <= stored_at


def _mark_mutation(row: ChatUnfinishedHook, turn: HookTurnInput, now: datetime) -> None:
    row.last_turn_seq = turn.turn_seq if turn.turn_seq > 0 else None
    row.last_turn_at = _as_utc(turn.turn_at) or now
    row.updated_at = now


def _matches_previous_schedule(row: ChatUnfinishedHook, cand: HookCandidate) -> bool:
    """Recognize stale requests using a superseded date without conflating future appointments."""
    if cand.due_date not in (row.previous_due_dates or ()):
        return False
    item = _row_to_item(row).model_copy(update={
        "due_date": cand.due_date,
        "dedupe_key": build_hook_dedupe_key(row.summary, row.target, cand.due_date),
    })
    return hooks_are_duplicates(item, cand)


def _blocked_candidate(row: ChatUnfinishedHook, cand: HookCandidate, turn: HookTurnInput) -> bool:
    repeated_closed_source = (
        row.status != "open" and turn.user_message_id and row.source_user_message_id == turn.user_message_id
    )
    if not (repeated_closed_source or _already_applied(row, turn)):
        return False
    if row.match_only:
        # Private closure references keep the calendar anchor used to interpret the original clause.
        return row.due_date is not None and matches_unmatched_closure(
            row.evidence_text, row.due_date, cand.summary, cand.target, cand.due_date
        )
    if cand.dedupe_key in (row.previous_dedupe_keys or ()):
        return True
    return hooks_are_duplicates(_row_to_item(row), cand) or _matches_previous_schedule(row, cand)


def _remember_schedule(row: ChatUnfinishedHook, prior: ChatUnfinishedHook) -> None:
    dates = set(row.previous_due_dates or ()) | set(prior.previous_due_dates or ())
    if prior.due_date is not None:
        dates.add(prior.due_date)
    row.previous_due_dates = sorted(dates)


def _remember_dedupe_key(row: ChatUnfinishedHook, old_key: str | None) -> None:
    if not old_key:
        return
    keys = list(row.previous_dedupe_keys or ())
    if old_key not in keys:
        keys.append(old_key)
    row.previous_dedupe_keys = keys[-20:]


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
        user_edited=bool(getattr(row, "user_edited", False)),
        user_edited_at=getattr(row, "user_edited_at", None),
        version=int(getattr(row, "version", 1) or 1),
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
        stmt = select(ChatUnfinishedHook).where(ChatUnfinishedHook.user_id == user_id, ~ChatUnfinishedHook.match_only)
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
            all_rows = list(
                self._db.execute(
                    select(ChatUnfinishedHook)
                    .where(ChatUnfinishedHook.user_id == user_id)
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
            open_rows = [r for r in all_rows if r.status == "open"]
            closed_rows = [r for r in all_rows if r.status != "open"]
            open_items = [_row_to_item(r) for r in open_rows]

            plan = extract_turn_hook_plan(open_items, turn)
            if not (plan.closures or plan.reschedules or plan.candidates or plan.unmatched_closures):
                self._db.commit()
                return open_items

            now = _db_clock_timestamp(self._db)
            row_by_id = {str(r.id): r for r in open_rows}

            # Preserve a newer clear close when its earlier creation has not completed yet.
            for clause in plan.unmatched_closures:
                if any(
                    row.match_only and row.evidence_text == clause and row.due_date == turn.reference_date
                    and _already_applied(row, turn)
                    for row in closed_rows
                ):
                    continue
                marker = ChatUnfinishedHook(
                    user_id=user_id, conversation_id=conversation_id, status="cancelled", match_only=True,
                    kind="user_todo", owner="user", summary=clause[:MAX_HOOK_SUMMARY_LEN],
                    due_date=turn.reference_date,
                    dedupe_key=build_hook_dedupe_key(clause, None, turn.reference_date),
                    evidence_source="user", evidence_text=clause[:MAX_HOOK_EVIDENCE_LEN],
                    source_user_message_id=turn.user_message_id, source_reply_message_id=turn.reply_message_id,
                    created_at=now, closed_at=now,
                )
                _mark_mutation(marker, turn, now)
                self._db.add(marker)
                closed_rows.append(marker)

            # 1) Close matched open hooks on explicit completion / cancellation evidence.
            for closure in plan.closures:
                row = row_by_id.get(closure.hook_id)
                if row is None or row.status != "open" or _already_applied(row, turn):
                    continue
                row.status = closure.status
                row.close_reason = closure.reason[:120]
                row.closed_at = now
                _mark_mutation(row, turn, now)

            # 2) Reschedule matched open hooks in place, merging cleanly if target dedupe_key already exists.
            for resched in plan.reschedules:
                row = row_by_id.get(resched.hook_id)
                if row is None or row.status != "open" or _already_applied(row, turn):
                    continue
                next_key = build_hook_dedupe_key(row.summary, row.target, resched.due_date)
                colliding = next(
                    (
                        other
                        for other in open_rows
                        if other.id != row.id and other.status == "open" and other.dedupe_key == next_key
                    ),
                    None,
                )
                if colliding is not None:
                    if _already_applied(colliding, turn):
                        continue
                    _remember_schedule(colliding, row)
                    colliding.evidence_text = resched.evidence_text[:240]
                    colliding.mention_count = int(colliding.mention_count or 1) + 1
                    _mark_mutation(colliding, turn, now)
                    row.status = "cancelled"
                    row.close_reason = "改期后与已有事项合并"
                    row.closed_at = now
                    _mark_mutation(row, turn, now)
                    continue
                if row.due_date != resched.due_date:
                    _remember_schedule(row, row)
                row.due_date = resched.due_date
                row.dedupe_key = next_key
                row.evidence_text = resched.evidence_text[:240]
                row.mention_count = int(row.mention_count or 1) + 1
                _mark_mutation(row, turn, now)

            # Flush status/dedupe_key mutations before checking remaining open rows for dedup.
            self._db.flush()
            active_rows = [r for r in open_rows if r.status == "open"]
            all_closed_rows = [*closed_rows, *(r for r in open_rows if r.status != "open")]

            # 3) Upsert / deduplicate new candidates against remaining open hooks (never resurrect closed hooks).
            for cand in plan.candidates:
                matched_row: ChatUnfinishedHook | None = None
                for row in active_rows:
                    if row.dedupe_key == cand.dedupe_key or hooks_are_duplicates(_row_to_item(row), cand):
                        matched_row = row
                        break

                if matched_row is not None:
                    if _already_applied(matched_row, turn):
                        continue
                    # C-09 write priority: automatic duplicate extraction never overwrites user-edited fields.
                    if not bool(getattr(matched_row, "user_edited", False)):
                        if cand.kind == "assistant_followup" and matched_row.kind != "assistant_followup":
                            matched_row.kind = cand.kind
                            matched_row.owner = cand.owner
                        next_due = matched_row.due_date or cand.due_date
                        next_target = matched_row.target or cand.target
                        next_key = build_hook_dedupe_key(matched_row.summary, next_target, next_due)
                        key_conflict = any(
                            other.id != matched_row.id and other.dedupe_key == next_key for other in active_rows
                        )
                        if not key_conflict:
                            matched_row.due_date = next_due
                            matched_row.target = next_target
                            matched_row.dedupe_key = next_key
                        if matched_row.evidence_source != cand.evidence_source:
                            matched_row.evidence_source = "both"
                        if len(cand.evidence_text) > len(matched_row.evidence_text or ""):
                            matched_row.evidence_text = cand.evidence_text[:240]
                    matched_row.mention_count = int(matched_row.mention_count or 1) + 1
                    _mark_mutation(matched_row, turn, now)
                else:
                    if any(_blocked_candidate(row, cand, turn) for row in (*active_rows, *all_closed_rows)):
                        continue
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
                    )
                    _mark_mutation(new_row, turn, now)
                    self._db.add(new_row)
                    self._db.flush()
                    active_rows.append(new_row)

            self._db.commit()
            return self.list_hooks(user_id, include_closed=False)
        except Exception:
            self._db.rollback()
            raise

    def create_user_hook(
        self,
        user_id: str,
        *,
        kind: HookKind,
        summary: str,
        target: str | None = None,
        due_date: date | None = None,
    ) -> UnfinishedHookItem:
        """Create (or user-confirm) one commitment item with explicit user authority."""
        clean_summary = clean_one_line(summary, MAX_HOOK_SUMMARY_LEN)
        if not clean_summary:
            raise ValueError("约定事项内容不能为空")
        clean_target = clean_one_line(target, MAX_HOOK_TARGET_LEN) or None
        owner = lex.KIND_OWNERS[kind]
        dedupe_key = build_hook_dedupe_key(clean_summary, clean_target, due_date)
        try:
            self._db.execute(
                text("SELECT pg_advisory_xact_lock(hashtext('chat_unfinished_hooks'), hashtext(:uid))"),
                {"uid": user_id},
            )
            now = _db_clock_timestamp(self._db)
            existing = self._db.execute(
                select(ChatUnfinishedHook)
                .where(
                    ChatUnfinishedHook.user_id == user_id,
                    ChatUnfinishedHook.status == "open",
                    ~ChatUnfinishedHook.match_only,
                    ChatUnfinishedHook.dedupe_key == dedupe_key,
                )
                .with_for_update()
            ).scalar_one_or_none()
            if existing is not None:
                existing.kind = kind
                existing.owner = owner
                existing.summary = clean_summary
                existing.target = clean_target
                existing.due_date = due_date
                existing.evidence_source = "user"
                existing.evidence_text = f"用户确认：{clean_summary}"[:MAX_HOOK_EVIDENCE_LEN]
                existing.user_edited = True
                existing.user_edited_at = now
                existing.last_turn_at = now
                existing.last_turn_seq = None
                existing.updated_at = now
                existing.version = int(existing.version or 1) + 1
                self._db.commit()
                self._db.refresh(existing)
                return _row_to_item(existing)

            new_row = ChatUnfinishedHook(
                user_id=user_id,
                conversation_id=None,
                kind=kind,
                owner=owner,
                status="open",
                summary=clean_summary,
                target=clean_target,
                due_date=due_date,
                dedupe_key=dedupe_key,
                evidence_source="user",
                evidence_text=f"用户登记：{clean_summary}"[:MAX_HOOK_EVIDENCE_LEN],
                last_turn_at=now,
                last_turn_seq=None,
                user_edited=True,
                user_edited_at=now,
                version=1,
                mention_count=1,
                created_at=now,
                updated_at=now,
            )
            self._db.add(new_row)
            self._db.commit()
            self._db.refresh(new_row)
            return _row_to_item(new_row)
        except Exception:
            self._db.rollback()
            raise

    def update_user_hook(
        self,
        user_id: str,
        hook_id: str,
        *,
        fields_set: frozenset[str],
        kind: HookKind | None = None,
        summary: str | None = None,
        target: str | None = None,
        due_date: date | None = None,
        status: HookStatus | None = None,
        close_reason: str | None = None,
    ) -> UnfinishedHookItem | None:
        """User-authoritative correction of one commitment item (blocks stale auto-writes)."""
        try:
            normalized = str(uuid.UUID(str(hook_id)))
        except (ValueError, AttributeError, TypeError):
            return None
        try:
            self._db.execute(
                text("SELECT pg_advisory_xact_lock(hashtext('chat_unfinished_hooks'), hashtext(:uid))"),
                {"uid": user_id},
            )
            row = self._db.execute(
                select(ChatUnfinishedHook)
                .where(
                    ChatUnfinishedHook.id == normalized,
                    ChatUnfinishedHook.user_id == user_id,
                    ~ChatUnfinishedHook.match_only,
                )
                .with_for_update()
            ).scalar_one_or_none()
            if row is None:
                self._db.commit()
                return None

            now = _db_clock_timestamp(self._db)
            old_due = row.due_date
            old_key = row.dedupe_key

            if "kind" in fields_set and kind is not None:
                row.kind = kind
                row.owner = lex.KIND_OWNERS[kind]
            if "summary" in fields_set:
                clean_summary = clean_one_line(summary, MAX_HOOK_SUMMARY_LEN)
                if not clean_summary:
                    raise ValueError("约定事项内容不能为空")
                row.summary = clean_summary
            if "target" in fields_set:
                row.target = clean_one_line(target, MAX_HOOK_TARGET_LEN) or None
            if "due_date" in fields_set:
                row.due_date = due_date
            if "status" in fields_set and status is not None:
                row.status = status
                if status == "open":
                    row.closed_at = None
                    row.close_reason = None
                else:
                    row.closed_at = now
                    if "close_reason" in fields_set:
                        row.close_reason = clean_one_line(close_reason, 120) or None
            elif "close_reason" in fields_set and row.status != "open":
                row.close_reason = clean_one_line(close_reason, 120) or None

            next_key = build_hook_dedupe_key(row.summary, row.target, row.due_date)
            if row.status == "open":
                collision = self._db.execute(
                    select(ChatUnfinishedHook.id).where(
                        ChatUnfinishedHook.user_id == user_id,
                        ChatUnfinishedHook.status == "open",
                        ~ChatUnfinishedHook.match_only,
                        ChatUnfinishedHook.id != row.id,
                        ChatUnfinishedHook.dedupe_key == next_key,
                    )
                ).scalar_one_or_none()
                if collision is not None:
                    raise ValueError("已存在相同的未完成约定，请合并或关闭重复项")

            if old_due != row.due_date and old_due is not None:
                dates = set(row.previous_due_dates or ())
                dates.add(old_due)
                row.previous_due_dates = sorted(dates)
            if old_key != next_key:
                _remember_dedupe_key(row, old_key)
            row.dedupe_key = next_key
            row.evidence_source = "user"
            row.evidence_text = f"用户更正：{row.summary}"[:MAX_HOOK_EVIDENCE_LEN]
            row.user_edited = True
            row.user_edited_at = now
            row.last_turn_at = now
            row.last_turn_seq = None
            row.updated_at = now
            row.version = int(row.version or 1) + 1
            self._db.commit()
            self._db.refresh(row)
            return _row_to_item(row)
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
            self._db.execute(
                text("SELECT pg_advisory_xact_lock(hashtext('chat_unfinished_hooks'), hashtext(:uid))"),
                {"uid": user_id},
            )
            row = self._db.execute(
                select(ChatUnfinishedHook)
                .where(
                    ChatUnfinishedHook.id == normalized,
                    ChatUnfinishedHook.user_id == user_id,
                    ~ChatUnfinishedHook.match_only,
                )
                .with_for_update()
            ).scalar_one_or_none()
            if row is None:
                self._db.commit()
                return None
            now = _db_clock_timestamp(self._db)
            row.status = status
            if reason is not None and reason.strip():
                row.close_reason = reason.strip()[:120]
            row.closed_at = now
            row.updated_at = now
            row.user_edited = True
            row.user_edited_at = now
            row.last_turn_at = now
            row.last_turn_seq = None
            row.version = int(row.version or 1) + 1
            self._db.commit()
            self._db.refresh(row)
            return _row_to_item(row)
        except Exception:
            self._db.rollback()
            raise


def get_unfinished_hook_port(db: Session = Depends(get_db)) -> UnfinishedHookPort:
    return DbUnfinishedHookAdapter(db)


__all__ = ["DbUnfinishedHookAdapter", "get_unfinished_hook_port"]
