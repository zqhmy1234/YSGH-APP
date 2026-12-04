"""C-12 L1 pure user self-report emotional tone extraction.

Only explicit, non-negated, present-tense evidence attributable to the user's own
current state may populate ``emotional_tone``. Third-party emotions (e.g.
"小王今天很焦虑") and metalinguistic/conceptual mentions (e.g.
"想了解焦虑这个词是什么意思") MUST return ``None``.
"""

from __future__ import annotations

import re
from typing import Literal

from app.domain.chat import _lexicons as lex

_ASCII_NAME_RE = re.compile(r"\b[A-Za-z]{2,}\b")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[。！？!?；;\n])")
_COMMA_SPLIT_RE = re.compile(r"[，,]+")
_INHERENT_PREFIXES = ("好", "很", "太", "真", "挺", "特别", "非常")
_AFFECTIVE_AFTER_PREFIXES = ("死了", "坏了", "极了", "透了", "得不行", "得很")


def _after_last_contrast(prefix: str) -> str:
    best_end = -1
    for cue in lex.CONTRAST_CUES:
        pos = prefix.rfind(cue)
        if pos >= 0:
            best_end = max(best_end, pos + len(cue))
    return prefix[best_end:] if best_end >= 0 else prefix


def _last_subject_match(prefix: str) -> tuple[int, int, Literal["first", "third"]] | None:
    """Return ``(start, end, kind)`` for the closest subject before an emotion keyword."""
    matches: list[tuple[int, int, Literal["first", "third"]]] = []
    occupied: list[tuple[int, int]] = []

    def _add(start: int, end: int, kind: Literal["first", "third"]) -> None:
        if not any(s <= start < e or s < end <= e for s, e in occupied):
            occupied.append((start, end))
            matches.append((start, end, kind))

    for w in lex.THIRD_PERSON_SUBJECTS:
        pos = 0
        while (idx := prefix.find(w, pos)) >= 0:
            _add(idx, idx + len(w), "third")
            pos = idx + len(w)

    for pat in lex.PRODUCTIVE_PERSON_PATTERNS:
        for m in pat.finditer(prefix):
            grp = 1 if m.lastindex else 0
            token = m.group(grp)
            if any(token.startswith(non_name) for non_name in lex.NON_NAME_PREFIX_WORDS):
                continue
            _add(m.start(grp), m.end(grp), "third")

    for w in lex.FIRST_PERSON_SUBJECTS:
        pos = 0
        while (idx := prefix.find(w, pos)) >= 0:
            _add(idx, idx + len(w), "first")
            pos = idx + len(w)

    if not matches:
        return None
    matches.sort(key=lambda item: item[0])
    return matches[-1]


def _last_subject_kind(prefix: str) -> Literal["first", "third", "none"]:
    m = _last_subject_match(prefix)
    return m[2] if m is not None else "none"


def _clause_negates_at(prefix: str) -> bool:
    """True if a negation phrase in ``prefix`` applies to the emotion keyword (no contrast after)."""
    window = _after_last_contrast(prefix[-14:])
    return any(neg in window for neg in lex.NEGATION_PHRASES)


def _clause_is_past_or_hypothetical(prefix: str) -> bool:
    if any(cue in prefix for cue in lex.HYPOTHETICAL_CUES):
        return True
    last_past = max((prefix.rfind(cue) for cue in lex.PAST_TENSE_CUES), default=-1)
    if last_past < 0:
        return False
    last_present = max((prefix.rfind(cue) for cue in lex.PRESENT_ANCHOR_CUES), default=-1)
    return last_present <= last_past


def _inside_quotes(clause: str, start: int, end: int) -> bool:
    return any(m.start() < start and end < m.end() for m in lex.QUOTED_SPAN_RE.finditer(clause))


def _is_metalinguistic_usage(
    clause: str,
    eff_prefix: str,
    after: str,
    subj_kind: Literal["first", "third", "none"],
) -> bool:
    if any(cue in eff_prefix for cue in lex.METALINGUISTIC_PREFIX_CUES):
        return True
    if after.startswith(lex.METALINGUISTIC_AFTER_PREFIXES):
        return True
    if after.startswith(("情绪", "心理", "状态")) and subj_kind != "first":
        return True
    if any(cue in clause for cue in lex.METALINGUISTIC_CLAUSE_CUES):
        return True
    stripped = lex.TRAILING_PUNCT_RE.sub("", clause).strip()
    is_question = bool(lex.QUESTION_END_RE.search(clause)) or stripped.endswith(("吗", "呢"))
    return is_question and subj_kind != "first"


def _has_affective_signal(eff_prefix: str, kw: str, after: str) -> bool:
    if kw in lex.INHERENT_SELF_EMOTION_KEYWORDS or kw.startswith(_INHERENT_PREFIXES):
        return True
    if lex.SELF_REPORT_DEGREE_END_RE.search(eff_prefix):
        return True
    return after.startswith(_AFFECTIVE_AFTER_PREFIXES)


def _first_person_targets_other(after_first: str) -> bool:
    """Reject '我觉得林志远很焦虑' while accepting '我觉得今天挺焦虑'."""
    m = lex.SELF_REPORT_PERCEPTION_RE.search(after_first)
    if m is None:
        return False
    tail = after_first[m.end() :].strip()
    if not tail or lex.SELF_REPORT_ADVERB_ONLY_RE.match(tail):
        return False
    return True


def _is_implicit_user_self_report(
    eff_prefix: str,
    kw: str,
    after: str,
    carried_first_person: bool,
) -> bool:
    if after.startswith(("我了", "我", "得我")) and kw in lex.CAUSATIVE_EMOTION_KEYWORDS:
        return True
    if not _has_affective_signal(eff_prefix, kw, after):
        return False

    trimmed = eff_prefix.strip()
    # 1) Pure adverbial/affective self-expression (e.g. "好焦虑", "但今天真的挺焦虑的", "好疲惫").
    if lex.SELF_REPORT_ADVERB_ONLY_RE.match(trimmed):
        return True

    # 2) Any unknown leading subject before a temporal marker (e.g. "林志远今天很焦虑") is non-user.
    temp_m = lex.SELF_REPORT_TEMPORAL_RE.search(trimmed)
    if temp_m is not None:
        before_temp = trimmed[: temp_m.start()].strip()
        if before_temp and not lex.SELF_REPORT_ADVERB_ONLY_RE.match(before_temp):
            return False

    # 3) Without an explicit "我", require either an active 1st-person subject from the
    #    same sentence OR a present/habitual time-anchored self-activity clause
    #    (e.g. "最近换工作好焦虑", "天天加班好焦虑"), never a bare non-user subject.
    if not carried_first_person and not lex.SELF_REPORT_TIME_START_RE.match(trimmed):
        return False
    if _ASCII_NAME_RE.search(trimmed):
        return False
    return True


def extract_explicit_emotional_tone(user_text: str) -> tuple[str | None, bool]:
    """Extract user emotional tone ONLY from explicit, non-negated, present-tense user self-report."""
    text = " ".join((user_text or "").split()).strip()
    if not text:
        return None, False

    cleared = False
    found_tone: str | None = None

    for sentence in (s.strip() for s in _SENTENCE_SPLIT_RE.split(text) if s.strip()):
        carried_first_person = False
        for clause in (c.strip() for c in _COMMA_SPLIT_RE.split(sentence) if c.strip()):
            clause_subj = _last_subject_kind(clause)
            if clause_subj != "third" and any(cue in clause for cue in lex.EMOTION_CLEAR_CUES):
                cleared = True
                found_tone = None
                if clause_subj == "first":
                    carried_first_person = True
                continue

            for label, keywords in lex.EMOTION_RULES:
                matched_here = False
                for kw in keywords:
                    start = 0
                    while (idx := clause.find(kw, start)) >= 0:
                        end = idx + len(kw)
                        prefix, after = clause[:idx], clause[end:]
                        eff_prefix = _after_last_contrast(prefix)
                        subj_match = _last_subject_match(eff_prefix)
                        subj_kind: Literal["first", "third", "none"] = (
                            subj_match[2] if subj_match is not None else "none"
                        )

                        if _inside_quotes(clause, idx, end) or _is_metalinguistic_usage(
                            clause, eff_prefix, after, subj_kind
                        ):
                            start = end
                            continue
                        if _clause_negates_at(prefix):
                            if subj_kind != "third":
                                cleared = True
                            start = end
                            continue
                        if _clause_is_past_or_hypothetical(prefix):
                            start = end
                            continue

                        if subj_kind == "third":
                            if not (
                                after.startswith(("我", "得我", "死我", "坏我"))
                                and kw in lex.CAUSATIVE_EMOTION_KEYWORDS
                            ):
                                start = end
                                continue
                        elif subj_kind == "first" and subj_match is not None:
                            if _first_person_targets_other(eff_prefix[subj_match[1] :]):
                                start = end
                                continue
                        else:
                            if not _is_implicit_user_self_report(
                                eff_prefix, kw, after, carried_first_person
                            ):
                                start = end
                                continue

                        found_tone, cleared, matched_here = label, False, True
                        break
                    if matched_here:
                        break
                if matched_here:
                    break

            if clause_subj == "first":
                carried_first_person = True
            elif clause_subj == "third":
                carried_first_person = False

    return found_tone, cleared


__all__ = ["extract_explicit_emotional_tone"]
