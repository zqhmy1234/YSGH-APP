"""Helper guards for ordering, row projection, and stale-turn prior-feature blocking on C-10/C-09 hooks."""

from __future__ import annotations

from datetime import UTC, date, datetime

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.db.models import ChatUnfinishedHook
from app.domain.chat._hook_parsing import (
    MAX_HOOK_TARGET_LEN,
    clean_one_line,
    matches_unmatched_closure,
)
from app.domain.chat.unfinished_hooks import (
    MAX_HOOK_SUMMARY_LEN,
    HookCandidate,
    HookTurnInput,
    UnfinishedHookItem,
    build_hook_dedupe_key,
    hooks_are_duplicates,
)

_PRIOR_FEATURE_PREFIX = "v1|"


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


def _encode_prior_feature(
    summary: str | None,
    target: str | None,
    due_date: date | None,
) -> str | None:
    """Encode pre-edit (target, summary, due_date) within 119 chars (<= String(128))."""
    clean_summary = clean_one_line(str(summary or "").replace("|", " "), MAX_HOOK_SUMMARY_LEN)
    if not clean_summary:
        return None
    clean_target = clean_one_line(str(target or "").replace("|", " "), MAX_HOOK_TARGET_LEN)
    due_str = due_date.isoformat() if due_date is not None else "none"
    return f"{_PRIOR_FEATURE_PREFIX}{clean_target}|{clean_summary}|{due_str}"[:128]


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
    row.previous_dedupe_keys = keys[-40:]


def _remember_snapshot(
    row: ChatUnfinishedHook,
    *,
    summary: str | None,
    target: str | None,
    due_date: date | None,
    dedupe_key: str | None = None,
) -> None:
    encoded = _encode_prior_feature(summary, target, due_date)
    if encoded:
        _remember_dedupe_key(row, encoded)
    if dedupe_key:
        _remember_dedupe_key(row, dedupe_key)


def _merge_previous_snapshots(row: ChatUnfinishedHook, prior: ChatUnfinishedHook) -> None:
    for key in prior.previous_dedupe_keys or ():
        _remember_dedupe_key(row, key)
    _remember_snapshot(
        row,
        summary=prior.summary,
        target=prior.target,
        due_date=prior.due_date,
        dedupe_key=prior.dedupe_key,
    )


def _prior_entry_to_item(base: UnfinishedHookItem, entry: str) -> UnfinishedHookItem | None:
    """Reconstruct a prior UnfinishedHookItem from either a v1 feature entry or a legacy unhashed key."""
    if not entry:
        return None
    if entry.startswith(_PRIOR_FEATURE_PREFIX):
        parts = entry[len(_PRIOR_FEATURE_PREFIX) :].split("|")
        if len(parts) != 3:
            return None
        raw_target, raw_summary, raw_date = parts
        prev_due: date | None = None
        if raw_date != "none":
            try:
                prev_due = date.fromisoformat(raw_date)
            except ValueError:
                return None
        prev_summary = clean_one_line(raw_summary, MAX_HOOK_SUMMARY_LEN)
        if not prev_summary:
            return None
        prev_target = clean_one_line(raw_target, MAX_HOOK_TARGET_LEN) or None
        return base.model_copy(
            update={
                "summary": prev_summary,
                "target": prev_target,
                "due_date": prev_due,
                "dedupe_key": build_hook_dedupe_key(prev_summary, prev_target, prev_due),
            }
        )

    parts = entry.split("|")
    if len(parts) != 3:
        return None
    raw_target, raw_core, raw_date = parts
    prev_due = None
    if raw_date != "none":
        try:
            prev_due = date.fromisoformat(raw_date)
        except ValueError:
            return None
    prev_summary = clean_one_line(raw_core, MAX_HOOK_SUMMARY_LEN)
    if not prev_summary:
        return None
    prev_target = clean_one_line(raw_target, MAX_HOOK_TARGET_LEN) or None
    return base.model_copy(
        update={
            "summary": prev_summary,
            "target": prev_target,
            "due_date": prev_due,
            "dedupe_key": entry,
        }
    )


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


def _matches_previous_schedule(row: ChatUnfinishedHook, cand: HookCandidate) -> bool:
    """Recognize stale requests using a superseded date without conflating future appointments."""
    if cand.due_date not in (row.previous_due_dates or ()):
        return False
    item = _row_to_item(row).model_copy(
        update={
            "due_date": cand.due_date,
            "dedupe_key": build_hook_dedupe_key(row.summary, row.target, cand.due_date),
        }
    )
    return hooks_are_duplicates(item, cand)


def _matches_prior_features(row: ChatUnfinishedHook, cand: HookCandidate) -> bool:
    """Match a stale candidate against pre-edit hook features (even when date is omitted or wording varies)."""
    entries = row.previous_dedupe_keys or ()
    if not entries:
        return False
    base = _row_to_item(row)
    known_dates = {d for d in (row.previous_due_dates or ()) if d is not None}
    if row.due_date is not None:
        known_dates.add(row.due_date)

    for entry in entries:
        if cand.dedupe_key == entry:
            return True
        prior_item = _prior_entry_to_item(base, entry)
        if prior_item is None:
            continue
        if hooks_are_duplicates(prior_item, cand):
            return True
        if cand.due_date is not None and cand.due_date in known_dates:
            dated = prior_item.model_copy(
                update={
                    "due_date": cand.due_date,
                    "dedupe_key": build_hook_dedupe_key(prior_item.summary, prior_item.target, cand.due_date),
                }
            )
            if hooks_are_duplicates(dated, cand):
                return True

    return False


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
    return (
        hooks_are_duplicates(_row_to_item(row), cand)
        or _matches_previous_schedule(row, cand)
        or _matches_prior_features(row, cand)
    )


__all__ = [
    "_already_applied",
    "_as_utc",
    "_blocked_candidate",
    "_db_clock_timestamp",
    "_mark_mutation",
    "_merge_previous_snapshots",
    "_remember_dedupe_key",
    "_remember_schedule",
    "_remember_snapshot",
    "_row_to_item",
]
