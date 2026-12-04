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
from app.domain.chat._emotion import extract_explicit_emotional_tone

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


def _is_user_question_clause(text: str) -> bool:
    if lex.QUESTION_END_RE.search(text) or any(m in text for m in lex.EXPLICIT_REQUEST_MARKERS):
        return True
    if not any(m in text for m in lex.USER_REQUEST_MARKERS):
        return False
    stripped = lex.DECLARATIVE_UNCERTAINTY_RE.sub("", text)
    return any(m in stripped for m in lex.USER_REQUEST_MARKERS)


def _extract_user_questions(user_text: str) -> list[str]:
    raw = " ".join((user_text or "").split()).strip()
    if not raw or _is_backchannel(raw):
        return []
    found: list[str] = []
    seen: set[str] = set()
    for seg in (s.strip() for s in re.split(r"(?<=[。！？!?；;\n])", raw) if s.strip()):
        if not _is_user_question_clause(seg):
            continue
        parts = [p.strip() for p in lex.SUBCLAUSE_SPLIT_RE.split(seg) if p.strip()]
        req_parts = [p for p in parts if _is_user_question_clause(p)]
        for cand in req_parts if req_parts else [seg]:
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
    return any(cue in text for cue in lex.REPLY_DEFERRAL_CUES) or bool(lex.REPLY_DEFERRAL_RE.search(text))


def _item_resolved_by_text(item: str, text: str) -> bool:
    if not text.strip():
        return False
    shared, ratio, _ = _overlap_score(item, text)
    return shared >= 2 or (shared >= 1 and ratio >= 0.4)


def _is_ack_or_meta_clause(clause: str) -> bool:
    """True when ``clause`` only acknowledges, defers, or frames a topic without answering."""
    cleaned = lex.TRAILING_PUNCT_RE.sub("", " ".join((clause or "").split()).strip())
    if not cleaned:
        return True
    if cleaned in lex.ACK_ONLY_CLAUSES or cleaned in lex.BACKCHANNEL_EXACT:
        return True
    if _reply_is_deferral(cleaned):
        return True
    no_particles = lex.TRAILING_PARTICLES_RE.sub("", cleaned).strip()
    if no_particles in lex.ACK_ONLY_CLAUSES or lex.ACK_CLAUSE_END_RE.search(no_particles):
        return True
    return bool(lex.META_TOPIC_CLAUSE_RE.match(cleaned))


def _non_question_declarative_clauses(reply_text: str) -> list[str]:
    """Return non-question, non-deferral clauses from ``reply_text`` (before stripping ack)."""
    clauses: list[str] = []
    for seg in (s.strip() for s in re.split(r"(?<=[。！？!?；;\n])", reply_text or "") if s.strip()):
        if lex.QUESTION_END_RE.search(seg) or _reply_is_deferral(seg):
            continue
        stripped_seg = lex.TRAILING_PUNCT_RE.sub("", seg).strip()
        if lex.REPLY_ECHO_QUESTION_RE.match(stripped_seg) and stripped_seg.endswith(("吗", "呢")):
            continue
        for sub in lex.SUBCLAUSE_SPLIT_RE.split(seg):
            cleaned = lex.TRAILING_PUNCT_RE.sub("", sub).strip()
            if cleaned and not _reply_is_deferral(cleaned):
                clauses.append(cleaned)
    return clauses


def _extract_substantive_answer_clauses(reply_text: str) -> list[str]:
    return [c for c in _non_question_declarative_clauses(reply_text) if not _is_ack_or_meta_clause(c)]


def _polar_answer_matches(question: str, reply_text: str, answer_clauses: list[str]) -> bool:
    """True when ``reply_text`` directly answers a polar (A-not-A / yes-no) question."""
    if _reply_is_deferral(reply_text) or _is_ack_only_reply(reply_text):
        return False
    if any(cue in question for cue in lex.POLAR_AVAILABILITY_QUESTION_CUES):
        if not answer_clauses:
            return False
        joined = " ".join(answer_clauses)
        if lex.POLAR_AVAILABILITY_ANSWER_RE.search(joined):
            return True
        return any(
            lex.TRAILING_PARTICLES_RE.sub("", c).strip() in lex.POLAR_AVAILABILITY_EXACT
            for c in answer_clauses
        )
    if any(cue in question for cue in lex.POLAR_FEASIBILITY_QUESTION_CUES):
        decl = _non_question_declarative_clauses(reply_text)
        return any(
            lex.TRAILING_PARTICLES_RE.sub("", c).strip() in lex.POLAR_FEASIBILITY_EXACT
            for c in decl
        )
    if any(cue in question for cue in lex.POLAR_TRUTH_QUESTION_CUES):
        decl = _non_question_declarative_clauses(reply_text)
        return any(
            lex.TRAILING_PARTICLES_RE.sub("", c).strip() in lex.POLAR_TRUTH_EXACT
            for c in decl
        )
    return False


def _reply_substantively_answers(question: str, reply_text: str) -> bool:
    """True only when ``reply_text`` provides answer evidence rather than ack/echo/mention."""
    if _is_ack_only_reply(reply_text):
        return False
    answer_clauses = _extract_substantive_answer_clauses(reply_text)
    if _polar_answer_matches(question, reply_text, answer_clauses):
        return True
    if not answer_clauses:
        return False
    body = " ".join(answer_clauses)
    shared, ratio, _ = _overlap_score(question, body)
    has_topic_anchor = shared >= 2 or (shared >= 1 and ratio >= 0.4) or (
        shared >= 1 and len(_content_tokens(body)) >= 4
    )
    if not has_topic_anchor:
        return False
    new_tokens = _content_tokens(body) - _content_tokens(question) - lex.META_FILLER_TOKENS
    has_concrete_fact = bool(lex.CONCRETE_FACT_RE.search(body))
    return len(new_tokens) >= 2 or has_concrete_fact


def _is_reply_echo_of_pending(ai_question: str, pending_items: list[str]) -> bool:
    """True when an assistant question merely echoes/restates an already-pending item."""
    ai_tokens = _content_tokens(ai_question)
    is_echo_framed = bool(lex.REPLY_ECHO_QUESTION_RE.match(ai_question))
    for item in pending_items:
        shared, min_ratio, _ = _overlap_score(ai_question, item)
        if shared < 2 and min_ratio < 0.5:
            continue
        if is_echo_framed:
            return True
        novel = ai_tokens - _content_tokens(item) - lex.ECHO_FILLER_TOKENS
        if shared >= 2 and len(novel) <= 1:
            return True
    return False


def _is_covered_by_pending(candidate: str, pending_items: list[str]) -> bool:
    cand_tokens = _content_tokens(candidate)
    if not cand_tokens:
        return False
    return any(cand_tokens <= _content_tokens(item) for item in pending_items)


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
            and _reply_substantively_answers(item, reply_text)
        ):
            continue
        remaining.append(item)

    user_questions = _extract_user_questions(user_text)
    if user_questions:
        if reply_deferred or reply_ack_only:
            for q in user_questions:
                if not _is_covered_by_pending(q, remaining):
                    remaining.append(q)
        else:
            for q in user_questions:
                if not _reply_substantively_answers(q, reply_text) and not _is_covered_by_pending(q, remaining):
                    remaining.append(q)

    for ai_q in _extract_reply_open_questions(reply_text):
        if not _is_reply_echo_of_pending(ai_q, remaining):
            remaining.append(ai_q)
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
