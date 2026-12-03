"""C-12 pure domain rules for the overwritable conversation state pointer.

L1 domain module: zero SQLAlchemy / HTTP / app.services imports.

Tracks three schema-validated fields per ``(user_id, conversation_id)``:
  1. ``current_topic``: concise active topic (``None`` when lacking evidence);
  2. ``emotional_tone``: user emotional tone ONLY from explicit, non-negated,
     present-tense first-person/user evidence (``None`` when lacking evidence);
  3. ``unanswered_items``: pending questions/requests not yet responded to
     (projected as whole items within the shared prompt budget so user-visible
     state and model outbound state match identically).
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.domain.chat import _lexicons as lex

MAX_TOPIC_LEN = 120
MAX_EXTRACTED_TOPIC_LEN = 48
MAX_EMOTIONAL_TONE_LEN = 64
MAX_UNANSWERED_ITEMS = 5
MAX_UNANSWERED_ITEM_LEN = 80

# 与 agent/src/agents/prompt_layers.py 的 MAX_STATE_POINTER_CHARS / STATE_POINTER_HEADER 逐字对齐：
# 公开状态与模型出站共用同一整条预算投影（绝不在条目中间截断、绝不出现"公开 5 条模型只见 3 条"）。
MAX_STATE_POINTER_RENDER_CHARS = 600
STATE_POINTER_HEADER = "【当前会话状态指针】（此刻状态，与旧对话或旧摘要冲突时以本指针为准；标注未知的项勿自行推定）"
MAX_STATE_POINTER_DATA_CHARS = MAX_STATE_POINTER_RENDER_CHARS - len(STATE_POINTER_HEADER) - 2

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


def project_state_pointer_fields(
    current_topic: str | None,
    emotional_tone: str | None,
    unanswered_items: Iterable[str],
    *,
    data_limit: int = MAX_STATE_POINTER_DATA_CHARS,
) -> tuple[str | None, str | None, tuple[str, ...]]:
    """Whole-item budget projection shared identically by storage, public API, and model outbound."""
    topic = _clean_line(current_topic, MAX_TOPIC_LEN)
    tone = _clean_line(emotional_tone, MAX_EMOTIONAL_TONE_LEN)
    topic_body = topic if topic else "未知"
    tone_body = tone if tone else "未知"
    prefix_len = len(f"当前话题：{topic_body}\n情绪基调：{tone_body}\n尚未回应：")
    remaining_budget = max(0, data_limit - prefix_len)

    fitted: list[str] = []
    seen: set[str] = set()
    used = 0
    for raw in unanswered_items:
        cleaned = _clean_line(raw, MAX_UNANSWERED_ITEM_LEN)
        if not cleaned:
            continue
        key = _norm_key(cleaned.rstrip("？?"))
        if key in seen:
            continue
        sep = 1 if fitted else 0
        if used + sep + len(cleaned) > remaining_budget:
            break
        seen.add(key)
        fitted.append(cleaned)
        used += sep + len(cleaned)
        if len(fitted) >= MAX_UNANSWERED_ITEMS:
            break
    return topic, tone, tuple(fitted)


def _content_tokens(text: str) -> set[str]:
    return {
        m.lower()
        for m in lex.CJK_OR_WORD_RE.findall(text or "")
        if not (len(m) == 1 and m.lower() in lex.STOP_CHARS)
    }


def _strip_generic_settings(text: str) -> str:
    out = text or ""
    for word in lex.GENERIC_SETTING_WORDS:
        out = out.replace(word, "")
    return out


def _overlap_score(a: str, b: str) -> tuple[int, float, float]:
    """Return ``(shared_count, min_ratio, jaccard)`` on substantive tokens."""
    ta, tb = _content_tokens(a), _content_tokens(b)
    if not ta or not tb:
        return 0, 0.0, 0.0
    shared = len(ta & tb)
    return shared, shared / min(len(ta), len(tb)), shared / len(ta | tb)


def _is_same_topic(previous_topic: str, candidate_topic: str) -> bool:
    """Require genuine distinctive overlap so shared place/time words never mask a topic switch."""
    raw_shared, raw_min, raw_jaccard = _overlap_score(previous_topic, candidate_topic)
    if raw_shared < 2:
        return False
    dist_shared, dist_min, dist_jaccard = _overlap_score(
        _strip_generic_settings(previous_topic),
        _strip_generic_settings(candidate_topic),
    )
    if dist_shared < 2:
        return False
    return (dist_shared >= 3 and dist_min >= 0.45) or (dist_min >= 0.45 and dist_jaccard >= 0.28)


def _is_backchannel(text: str) -> bool:
    cleaned = lex.TRAILING_PUNCT_RE.sub("", " ".join((text or "").split()).strip()).lower()
    if not cleaned or cleaned in lex.BACKCHANNEL_EXACT:
        return True
    if len(cleaned) <= 6 and not lex.QUESTION_END_RE.search(text or ""):
        stripped = cleaned
        for word in sorted(lex.BACKCHANNEL_EXACT, key=len, reverse=True):
            stripped = stripped.replace(word, "")
        if not stripped.strip("，,、！!。 "):
            return True
    return False


def _is_ack_only_reply(reply_text: str) -> bool:
    """True when the assistant only acknowledged listening without answering substance."""
    raw = " ".join((reply_text or "").split()).strip()
    if not raw:
        return True
    clauses = [
        lex.TRAILING_PUNCT_RE.sub("", c).strip()
        for c in lex.EMOTION_CLAUSE_SPLIT_RE.split(raw)
        if lex.TRAILING_PUNCT_RE.sub("", c).strip()
    ]
    if not clauses:
        return True
    return all(c in lex.ACK_ONLY_CLAUSES or c in lex.BACKCHANNEL_EXACT for c in clauses)


def _strip_switch_prefix(text: str) -> tuple[bool, str]:
    raw = " ".join((text or "").split()).strip()
    clauses = [c.strip() for c in lex.CLAUSE_SPLIT_RE.split(raw) if c.strip()]
    for idx, clause in enumerate(clauses):
        for pat in lex.TOPIC_SWITCH_PATTERNS:
            m = pat.match(clause)
            if m:
                tail = clause[m.end() :].strip()
                rest = " ".join(clauses[idx + 1 :]).strip()
                return True, tail if tail else rest
    for pat in lex.TOPIC_SWITCH_PATTERNS:
        m = pat.match(raw)
        if m:
            return True, raw[m.end() :].strip()
    return False, raw


def _distill_topic_clause(raw: str) -> str | None:
    text = " ".join((raw or "").split()).strip()
    if not text or _is_backchannel(text):
        return None
    clauses = [c.strip() for c in lex.CLAUSE_SPLIT_RE.split(text) if c.strip()]
    chosen = ""
    for clause in clauses:
        if _is_backchannel(clause):
            continue
        for sub in (s.strip() for s in lex.SUBCLAUSE_SPLIT_RE.split(clause) if s.strip()):
            if not _is_backchannel(sub) and len(_content_tokens(sub)) >= 2:
                chosen = sub
                break
        if chosen:
            break
    chosen = chosen or (clauses[0] if clauses else text)

    candidate = chosen
    for _ in range(3):
        before = candidate
        for pat in lex.TOPIC_FILLER_PATTERNS:
            candidate = pat.sub("", candidate).strip()
        if candidate == before:
            break

    candidate = lex.TRAILING_PUNCT_RE.sub(
        "", lex.TRAILING_PARTICLES_RE.sub("", lex.TRAILING_PUNCT_RE.sub("", candidate).strip()).strip()
    ).strip()
    if not candidate or _is_backchannel(candidate) or len(_content_tokens(candidate)) < 2:
        fallback = lex.TRAILING_PARTICLES_RE.sub("", lex.TRAILING_PUNCT_RE.sub("", chosen).strip()).strip()
        if not fallback or _is_backchannel(fallback) or len(_content_tokens(fallback)) < 2:
            return None
        candidate = fallback
    return candidate[:MAX_EXTRACTED_TOPIC_LEN]


def _last_subject_kind(prefix: str) -> Literal["first", "third", "none"]:
    """Determine whether the closest subject before an emotion keyword is 1st-person or 3rd-person."""
    matches: list[tuple[int, int, Literal["first", "third"]]] = []
    occupied: list[tuple[int, int]] = []

    def _collect(words: tuple[str, ...], kind: Literal["first", "third"]) -> None:
        for w in words:
            start = 0
            while (idx := prefix.find(w, start)) >= 0:
                end = idx + len(w)
                if not any(s <= idx < e or s < end <= e for s, e in occupied):
                    occupied.append((idx, end))
                    matches.append((idx, end, kind))
                start = end

    _collect(lex.THIRD_PERSON_SUBJECTS, "third")
    _collect(lex.FIRST_PERSON_SUBJECTS, "first")
    if not matches:
        return "none"
    matches.sort(key=lambda item: item[0])
    return matches[-1][2]


def _clause_negates_at(prefix: str) -> bool:
    """True if a negation phrase in ``prefix`` applies to the emotion keyword (no contrast after)."""
    window = prefix[-14:]
    for cue in lex.CONTRAST_CUES:
        if (pos := window.rfind(cue)) >= 0:
            window = window[pos + len(cue) :]
    return any(neg in window for neg in lex.NEGATION_PHRASES)


def _clause_is_past_or_hypothetical(prefix: str) -> bool:
    if any(cue in prefix for cue in lex.HYPOTHETICAL_CUES):
        return True
    last_past = max((prefix.rfind(cue) for cue in lex.PAST_TENSE_CUES), default=-1)
    if last_past < 0:
        return False
    last_present = max((prefix.rfind(cue) for cue in lex.PRESENT_ANCHOR_CUES), default=-1)
    return last_present <= last_past


def extract_explicit_emotional_tone(user_text: str) -> tuple[str | None, bool]:
    """Extract user emotional tone ONLY from explicit, non-negated, present-tense user evidence."""
    text = " ".join((user_text or "").split()).strip()
    if not text:
        return None, False

    clauses = [c.strip() for c in lex.EMOTION_CLAUSE_SPLIT_RE.split(text) if c.strip()]
    cleared = False
    found_tone: str | None = None

    for clause in clauses:
        if any(cue in clause for cue in lex.EMOTION_CLEAR_CUES):
            cleared = True
            found_tone = None
            continue
        for label, keywords in lex.EMOTION_RULES:
            matched_here = False
            for kw in keywords:
                start = 0
                while (idx := clause.find(kw, start)) >= 0:
                    prefix, after = clause[:idx], clause[idx + len(kw) :]
                    if _clause_negates_at(prefix):
                        cleared = True
                        start = idx + len(kw)
                        continue
                    if _clause_is_past_or_hypothetical(prefix):
                        start = idx + len(kw)
                        continue
                    if _last_subject_kind(prefix) == "third" and not after.startswith(("我", "得我")):
                        start = idx + len(kw)
                        continue
                    found_tone, cleared, matched_here = label, False, True
                    break
                if matched_here:
                    break
            if matched_here:
                break

    return found_tone, cleared


def _is_phatic_question(text: str) -> bool:
    cleaned = lex.TRAILING_PUNCT_RE.sub("", " ".join((text or "").split()).strip())
    return not cleaned or cleaned in lex.BACKCHANNEL_EXACT or any(c in cleaned for c in lex.PHATIC_QUESTION_CUES)


def _normalize_item(text: str) -> str | None:
    cleaned = lex.TRAILING_PUNCT_RE.sub("", " ".join((text or "").split()).strip()).strip()
    for pat in lex.TOPIC_SWITCH_PATTERNS:
        cleaned = pat.sub("", cleaned).strip()
    cleaned = re.sub(r"^(?:那|那么|还有|另外|顺便|请问|请|麻烦|再)[，,、\s]*", "", cleaned).strip()
    cleaned = re.sub(r"^(?:帮我|告诉我)[，,、\s]*", "", cleaned).strip()
    if not cleaned or len(cleaned) < 4 or _is_phatic_question(cleaned):
        return None
    return cleaned[:MAX_UNANSWERED_ITEM_LEN]


def _extract_user_questions(user_text: str) -> list[str]:
    raw = " ".join((user_text or "").split()).strip()
    if not raw or _is_backchannel(raw):
        return []
    found: list[str] = []
    seen: set[str] = set()
    for seg in (s.strip() for s in re.split(r"(?<=[。！？!?；;\n])", raw) if s.strip()):
        if not lex.QUESTION_END_RE.search(seg) and not any(m in seg for m in lex.USER_REQUEST_MARKERS):
            continue
        parts = [p.strip() for p in lex.SUBCLAUSE_SPLIT_RE.split(seg) if p.strip()]
        req_parts = [
            p for p in parts if lex.QUESTION_END_RE.search(p) or any(m in p for m in lex.USER_REQUEST_MARKERS)
        ]
        for cand in req_parts if len(req_parts) >= 2 else [seg]:
            item = _normalize_item(cand)
            if item and (key := _norm_key(item)) not in seen:
                seen.add(key)
                found.append(item)
    return found


def _extract_reply_open_questions(reply_text: str) -> list[str]:
    raw = " ".join((reply_text or "").split()).strip()
    if not raw:
        return []
    found: list[str] = []
    seen: set[str] = set()
    for seg in (s.strip() for s in re.split(r"(?<=[。！？!?；;\n])", raw) if s.strip()):
        if not lex.QUESTION_END_RE.search(seg):
            continue
        item = _normalize_item(seg)
        if item and (key := _norm_key(item)) not in seen:
            seen.add(key)
            found.append(f"{item}？"[:MAX_UNANSWERED_ITEM_LEN])
    return found[-2:]


def _reply_is_deferral(reply_text: str) -> bool:
    text = " ".join((reply_text or "").split()).strip()
    return any(cue in text for cue in lex.REPLY_DEFERRAL_CUES)


def _item_resolved_by_text(item: str, text: str) -> bool:
    if not text.strip():
        return False
    shared, ratio, _ = _overlap_score(item, text)
    return shared >= 2 or (shared >= 1 and ratio >= 0.4)


def _reply_substantively_answers(question: str, reply_text: str) -> bool:
    """True only when ``reply_text`` actually addresses ``question`` rather than just acknowledging."""
    if _reply_is_deferral(reply_text) or _is_ack_only_reply(reply_text):
        return False
    if _item_resolved_by_text(question, reply_text):
        return True
    non_ack = [
        seg.strip()
        for seg in re.split(r"(?<=[。！？!?；;\n])", reply_text)
        if seg.strip()
        and not lex.QUESTION_END_RE.search(seg.strip())
        and not _is_ack_only_reply(seg.strip())
    ]
    if not non_ack:
        return False
    body = " ".join(non_ack)
    shared, _, _ = _overlap_score(question, body)
    return shared >= 1 and len(_content_tokens(body)) >= 4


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
    user_dismissed = any(cue in user_text for cue in lex.DISMISS_CUES)
    reply_deferred = _reply_is_deferral(reply_text)
    reply_ack_only = _is_ack_only_reply(reply_text)

    prev_items = list(prev.unanswered_items)
    answered_prev_question = bool(
        prev_items
        and not explicit_switch
        and not backchannel
        and any(item.endswith(("？", "?")) and _item_resolved_by_text(item, user_text) for item in prev_items)
    )

    topic_switched = False
    next_topic = prev.current_topic
    if explicit_switch:
        topic_switched, next_topic = True, extracted_topic
    elif extracted_topic is not None:
        if prev.current_topic is None:
            next_topic = extracted_topic
        elif _is_same_topic(prev.current_topic, extracted_topic):
            next_topic = prev.current_topic
        elif answered_prev_question and not _extract_user_questions(user_text):
            next_topic = prev.current_topic
        else:
            topic_switched, next_topic = True, extracted_topic

    explicit_tone, explicitly_cleared = extract_explicit_emotional_tone(user_text)
    if explicit_tone is not None:
        next_tone: str | None = explicit_tone
    elif explicitly_cleared or topic_switched:
        next_tone = None
    else:
        next_tone = prev.emotional_tone

    remaining: list[str] = []
    for item in prev_items:
        is_ai_question = item.endswith(("？", "?"))
        if user_dismissed or explicit_switch or (topic_switched and is_ai_question):
            continue
        if is_ai_question and not backchannel:
            if _item_resolved_by_text(item, user_text) or (
                len(prev_items) == 1 and not _extract_user_questions(user_text)
            ):
                continue
        if (
            not is_ai_question
            and not reply_deferred
            and not reply_ack_only
            and _item_resolved_by_text(item, reply_text)
        ):
            continue
        remaining.append(item)

    user_questions = _extract_user_questions(user_text)
    if user_questions:
        if reply_deferred or reply_ack_only:
            remaining.extend(user_questions)
        else:
            for q in user_questions:
                if not _reply_substantively_answers(q, reply_text):
                    remaining.append(q)

    remaining.extend(_extract_reply_open_questions(reply_text))
    proj_topic, proj_tone, proj_items = project_state_pointer_fields(next_topic, next_tone, remaining)
    next_version = prev.version + 1 if prev.source == "conversation" else 1

    return ChatStatePointerSnapshot(
        user_id=user_id,
        conversation_id=conversation_id,
        current_topic=proj_topic,
        emotional_tone=proj_tone,
        unanswered_items=proj_items,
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
    "MAX_STATE_POINTER_DATA_CHARS",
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
    "project_state_pointer_fields",
]
