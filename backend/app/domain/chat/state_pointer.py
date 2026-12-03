"""C-12 pure domain rules for the overwritable conversation state pointer.

L1 domain module: zero SQLAlchemy / HTTP / app.services imports.

Tracks three schema-validated fields per ``(user_id, conversation_id)``:
  1. ``current_topic``: concise active topic (``None`` when lacking evidence);
  2. ``emotional_tone``: user emotional tone ONLY from explicit user evidence
     with negation guards (``None`` when lacking evidence — never fabricated);
  3. ``unanswered_items``: pending questions/requests not yet responded to
     (resolved items disappear as soon as addressed or dropped).
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.domain.chat._lexicons import (
    BACKCHANNEL_EXACT,
    CJK_OR_WORD_RE,
    CLAUSE_SPLIT_RE,
    DISMISS_CUES,
    EMOTION_CLEAR_CUES,
    EMOTION_RULES,
    NEGATION_WORDS,
    PHATIC_QUESTION_CUES,
    QUESTION_END_RE,
    REPLY_DEFERRAL_CUES,
    STOP_CHARS,
    SUBCLAUSE_SPLIT_RE,
    TOPIC_FILLER_PATTERNS,
    TOPIC_SWITCH_PATTERNS,
    TRAILING_PARTICLES_RE,
    TRAILING_PUNCT_RE,
    USER_REQUEST_MARKERS,
)

MAX_TOPIC_LEN = 120
MAX_EXTRACTED_TOPIC_LEN = 48
MAX_EMOTIONAL_TONE_LEN = 64
MAX_UNANSWERED_ITEMS = 5
MAX_UNANSWERED_ITEM_LEN = 80
MAX_STATE_POINTER_RENDER_CHARS = 360

STATE_POINTER_HEADER = (
    "【当前会话状态指针】（此刻状态，与旧对话或旧摘要冲突时以本指针为准；标注未知的项勿自行推定）"
)

StatePointerSource = Literal["conversation", "empty"]


class ChatStatePointerSnapshot(BaseModel):
    """Schema-validated snapshot of one conversation's overwritable state pointer."""

    model_config = ConfigDict(frozen=True)

    user_id: str
    conversation_id: str | None = None
    current_topic: str | None = None
    emotional_tone: str | None = None
    unanswered_items: tuple[str, ...] = ()
    last_user_message_id: str | None = None
    last_reply_message_id: str | None = None
    last_turn_seq: int = 0
    last_turn_at: datetime | None = None
    version: int = 0
    updated_at: datetime | None = None
    source: StatePointerSource = "empty"


class StatePointerTurnInput(BaseModel):
    """Committed turn facts used to compute the next state pointer."""

    model_config = ConfigDict(frozen=True)

    user_text: str = Field(..., min_length=1)
    reply_text: str = Field(..., min_length=1)
    user_message_id: str | None = None
    reply_message_id: str | None = None
    turn_seq: int = 0
    turn_at: datetime | None = None


def empty_state_pointer(
    user_id: str,
    conversation_id: str | None = None,
) -> ChatStatePointerSnapshot:
    """Return an honest empty state pointer (all fields unknown/empty, never fabricated)."""
    return ChatStatePointerSnapshot(
        user_id=user_id,
        conversation_id=conversation_id,
        current_topic=None,
        emotional_tone=None,
        unanswered_items=(),
        last_user_message_id=None,
        last_reply_message_id=None,
        last_turn_seq=0,
        last_turn_at=None,
        version=0,
        updated_at=None,
        source="empty",
    )


def _clean_line(value: Any, limit: int) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split()).strip()
    if not text:
        return None
    return text[:limit]


def _norm_key(text: str) -> str:
    return unicodedata.normalize("NFKC", text).strip().casefold()


def _content_tokens(text: str) -> set[str]:
    out: set[str] = set()
    for match in CJK_OR_WORD_RE.findall(text or ""):
        token = match.lower()
        if len(token) == 1 and token in STOP_CHARS:
            continue
        out.add(token)
    return out


def _overlap_score(a: str, b: str) -> tuple[int, float]:
    ta = _content_tokens(a)
    tb = _content_tokens(b)
    if not ta or not tb:
        return 0, 0.0
    shared = len(ta & tb)
    denom = min(len(ta), len(tb))
    return shared, shared / denom if denom else 0.0


def _is_backchannel(text: str) -> bool:
    cleaned = TRAILING_PUNCT_RE.sub("", " ".join((text or "").split()).strip()).lower()
    if not cleaned:
        return True
    if cleaned in BACKCHANNEL_EXACT:
        return True
    if len(cleaned) <= 6 and not QUESTION_END_RE.search(text or ""):
        stripped = cleaned
        for word in sorted(BACKCHANNEL_EXACT, key=len, reverse=True):
            if word in stripped:
                stripped = stripped.replace(word, "")
        if not stripped.strip("，,、！!。 "):
            return True
    return False


def _strip_switch_prefix(text: str) -> tuple[bool, str]:
    raw = " ".join((text or "").split()).strip()
    clauses = [c.strip() for c in CLAUSE_SPLIT_RE.split(raw) if c.strip()]
    for idx, clause in enumerate(clauses):
        for pat in TOPIC_SWITCH_PATTERNS:
            m = pat.match(clause)
            if m:
                tail = clause[m.end() :].strip()
                rest = " ".join(clauses[idx + 1 :]).strip()
                return True, tail if tail else rest
    for pat in TOPIC_SWITCH_PATTERNS:
        m = pat.match(raw)
        if m:
            return True, raw[m.end() :].strip()
    return False, raw


def _distill_topic_clause(raw: str) -> str | None:
    text = " ".join((raw or "").split()).strip()
    if not text or _is_backchannel(text):
        return None
    clauses = [c.strip() for c in CLAUSE_SPLIT_RE.split(text) if c.strip()]
    chosen = ""
    for clause in clauses:
        if _is_backchannel(clause):
            continue
        subclauses = [s.strip() for s in SUBCLAUSE_SPLIT_RE.split(clause) if s.strip()]
        for sub in subclauses:
            if not _is_backchannel(sub) and len(_content_tokens(sub)) >= 2:
                chosen = sub
                break
        if chosen:
            break
    if not chosen:
        chosen = clauses[0] if clauses else text

    candidate = chosen
    for _ in range(2):
        before = candidate
        for pat in TOPIC_FILLER_PATTERNS:
            candidate = pat.sub("", candidate).strip()
        if candidate == before:
            break

    candidate = TRAILING_PUNCT_RE.sub("", candidate).strip()
    candidate = TRAILING_PARTICLES_RE.sub("", candidate).strip()
    candidate = TRAILING_PUNCT_RE.sub("", candidate).strip()
    if not candidate or _is_backchannel(candidate) or len(_content_tokens(candidate)) < 2:
        fallback = TRAILING_PUNCT_RE.sub("", chosen).strip()
        fallback = TRAILING_PARTICLES_RE.sub("", fallback).strip()
        if not fallback or _is_backchannel(fallback) or len(_content_tokens(fallback)) < 2:
            return None
        candidate = fallback
    return candidate[:MAX_EXTRACTED_TOPIC_LEN]


def extract_explicit_emotional_tone(user_text: str) -> tuple[str | None, bool]:
    """Extract user emotional tone ONLY when explicit user evidence exists.

    Returns ``(tone, explicitly_cleared)``. Never infers tone from neutral facts
    or task queries; respects negation guards (e.g., ``不焦虑`` / ``没生气``).
    """
    text = " ".join((user_text or "").split()).strip()
    if not text:
        return None, False

    cleared = any(cue in text for cue in EMOTION_CLEAR_CUES)
    for label, keywords in EMOTION_RULES:
        for kw in keywords:
            start = 0
            while True:
                idx = text.find(kw, start)
                if idx < 0:
                    break
                prefix = text[max(0, idx - 3) : idx]
                negated = any(prefix.endswith(neg) for neg in NEGATION_WORDS)
                if not negated:
                    return label, False
                cleared = True
                start = idx + len(kw)
    return None, cleared


def _is_phatic_question(text: str) -> bool:
    cleaned = TRAILING_PUNCT_RE.sub("", " ".join((text or "").split()).strip())
    if not cleaned or cleaned in BACKCHANNEL_EXACT:
        return True
    return any(cue in cleaned for cue in PHATIC_QUESTION_CUES)


def _normalize_item(text: str) -> str | None:
    cleaned = " ".join((text or "").split()).strip()
    cleaned = TRAILING_PUNCT_RE.sub("", cleaned).strip()
    for pat in TOPIC_SWITCH_PATTERNS:
        cleaned = pat.sub("", cleaned).strip()
    cleaned = re.sub(r"^(?:那|那么|还有|另外|顺便|请问|麻烦)[，,、\s]*", "", cleaned).strip()
    if not cleaned or len(cleaned) < 4 or _is_phatic_question(cleaned):
        return None
    return cleaned[:MAX_UNANSWERED_ITEM_LEN]


def _extract_user_questions(user_text: str) -> list[str]:
    raw = " ".join((user_text or "").split()).strip()
    if not raw or _is_backchannel(raw):
        return []
    segments = [seg.strip() for seg in re.split(r"(?<=[。！？!?；;\n])", raw) if seg.strip()]
    found: list[str] = []
    seen: set[str] = set()
    for seg in segments:
        has_qmark = bool(QUESTION_END_RE.search(seg))
        has_marker = any(marker in seg for marker in USER_REQUEST_MARKERS)
        if not has_qmark and not has_marker:
            continue
        parts = [p.strip() for p in SUBCLAUSE_SPLIT_RE.split(seg) if p.strip()]
        request_parts = [
            p
            for p in parts
            if QUESTION_END_RE.search(p) or any(marker in p for marker in USER_REQUEST_MARKERS)
        ]
        candidates = request_parts if len(request_parts) >= 2 else [seg]
        for cand in candidates:
            item = _normalize_item(cand)
            if not item:
                continue
            key = _norm_key(item)
            if key not in seen:
                seen.add(key)
                found.append(item)
    return found


def _extract_reply_open_questions(reply_text: str) -> list[str]:
    raw = " ".join((reply_text or "").split()).strip()
    if not raw:
        return []
    segments = [seg.strip() for seg in re.split(r"(?<=[。！？!?；;\n])", raw) if seg.strip()]
    found: list[str] = []
    seen: set[str] = set()
    for seg in segments:
        if not QUESTION_END_RE.search(seg):
            continue
        item = _normalize_item(seg)
        if not item:
            continue
        key = _norm_key(item)
        if key not in seen:
            seen.add(key)
            found.append(f"{item}？"[:MAX_UNANSWERED_ITEM_LEN])
    return found[-2:]


def _reply_is_deferral(reply_text: str) -> bool:
    text = " ".join((reply_text or "").split()).strip()
    return any(cue in text for cue in REPLY_DEFERRAL_CUES)


def _item_resolved_by_text(item: str, text: str) -> bool:
    if not text.strip():
        return False
    shared, ratio = _overlap_score(item, text)
    return shared >= 2 or (shared >= 1 and ratio >= 0.4)


def _merge_unanswered_items(items: Iterable[str]) -> tuple[str, ...]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in items:
        cleaned = _clean_line(raw, MAX_UNANSWERED_ITEM_LEN)
        if not cleaned:
            continue
        key = _norm_key(cleaned.rstrip("？?"))
        if key in seen:
            continue
        seen.add(key)
        out.append(cleaned)
        if len(out) >= MAX_UNANSWERED_ITEMS:
            break
    return tuple(out)


def compute_next_state_pointer(
    previous: ChatStatePointerSnapshot | None,
    turn: StatePointerTurnInput,
    *,
    user_id: str,
    conversation_id: str,
) -> ChatStatePointerSnapshot:
    """Deterministically compute the next overwritable conversation state pointer."""
    prev = previous or empty_state_pointer(user_id, conversation_id)
    user_text = turn.user_text.strip()
    reply_text = turn.reply_text.strip()

    explicit_switch, topic_source = _strip_switch_prefix(user_text)
    extracted_topic = _distill_topic_clause(topic_source)
    backchannel = _is_backchannel(user_text)
    user_dismissed = any(cue in user_text for cue in DISMISS_CUES)
    reply_deferred = _reply_is_deferral(reply_text)

    prev_items = list(prev.unanswered_items)
    answered_prev_question = False
    if prev_items and not explicit_switch and not backchannel:
        for item in prev_items:
            if item.endswith(("？", "?")) and _item_resolved_by_text(item, user_text):
                answered_prev_question = True
                break

    topic_switched = False
    next_topic = prev.current_topic
    if explicit_switch:
        topic_switched = True
        next_topic = extracted_topic
    elif extracted_topic is not None:
        if prev.current_topic is None:
            next_topic = extracted_topic
        else:
            shared, ratio = _overlap_score(prev.current_topic, extracted_topic)
            if shared >= 2 or ratio >= 0.34:
                next_topic = prev.current_topic
            elif answered_prev_question and not _extract_user_questions(user_text):
                next_topic = prev.current_topic
            else:
                topic_switched = True
                next_topic = extracted_topic

    explicit_tone, explicitly_cleared = extract_explicit_emotional_tone(user_text)
    if explicit_tone is not None:
        next_tone: str | None = explicit_tone
    elif explicitly_cleared or topic_switched:
        next_tone = None
    elif backchannel:
        next_tone = prev.emotional_tone
    else:
        next_tone = prev.emotional_tone

    remaining: list[str] = []
    for item in prev_items:
        is_ai_question = item.endswith(("？", "?"))
        if user_dismissed or explicit_switch:
            continue
        if topic_switched and is_ai_question:
            continue
        if is_ai_question and not backchannel:
            if _item_resolved_by_text(item, user_text) or (
                len(prev_items) == 1 and not _extract_user_questions(user_text)
            ):
                continue
        if not is_ai_question and not reply_deferred and _item_resolved_by_text(item, reply_text):
            continue
        remaining.append(item)

    user_questions = _extract_user_questions(user_text)
    if user_questions:
        if reply_deferred:
            remaining.extend(user_questions)
        elif len(user_questions) >= 2:
            for q in user_questions:
                if not _item_resolved_by_text(q, reply_text):
                    remaining.append(q)
        else:
            q = user_questions[0]
            if len(_content_tokens(reply_text)) < 2:
                remaining.append(q)

    remaining.extend(_extract_reply_open_questions(reply_text))
    next_items = _merge_unanswered_items(remaining)
    next_version = prev.version + 1 if prev.source == "conversation" else 1

    return ChatStatePointerSnapshot(
        user_id=user_id,
        conversation_id=conversation_id,
        current_topic=_clean_line(next_topic, MAX_TOPIC_LEN),
        emotional_tone=_clean_line(next_tone, MAX_EMOTIONAL_TONE_LEN),
        unanswered_items=next_items,
        last_user_message_id=turn.user_message_id,
        last_reply_message_id=turn.reply_message_id,
        last_turn_seq=turn.turn_seq,
        last_turn_at=turn.turn_at,
        version=next_version,
        updated_at=turn.turn_at,
        source="conversation",
    )


__all__ = [
    "ChatStatePointerSnapshot",
    "MAX_EMOTIONAL_TONE_LEN",
    "MAX_EXTRACTED_TOPIC_LEN",
    "MAX_STATE_POINTER_RENDER_CHARS",
    "MAX_TOPIC_LEN",
    "MAX_UNANSWERED_ITEM_LEN",
    "MAX_UNANSWERED_ITEMS",
    "STATE_POINTER_HEADER",
    "StatePointerSource",
    "StatePointerTurnInput",
    "compute_next_state_pointer",
    "empty_state_pointer",
    "extract_explicit_emotional_tone",
]
