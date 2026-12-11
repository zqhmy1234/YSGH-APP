"""Pure text/date/target/dedupe helpers for C-10 unfinished hooks (L1 domain)."""

from __future__ import annotations

import calendar
import hashlib
import re
import unicodedata
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from app.domain.chat import _hook_lexicons as lex
from app.domain.chat import _lexicons as state_lex

MAX_HOOK_SUMMARY_LEN = 64
MAX_HOOK_TARGET_LEN = 40
MAX_HOOK_EVIDENCE_LEN = 240
MAX_HOOK_DEDUPE_KEY_LEN = 128


def clean_one_line(value: Any, limit: int) -> str:
    return " ".join(str(value or "").split()).strip()[:limit]


def content_tokens(text: str) -> set[str]:
    return {
        m.lower()
        for m in lex.CJK_OR_WORD_RE.findall(text or "")
        if not (len(m) == 1 and m.lower() in lex.STOP_CHARS)
    }


def _safe_date(year: int, month: int, day: int) -> date | None:
    if not (1 <= month <= 12):
        return None
    max_day = calendar.monthrange(year, month)[1]
    if not (1 <= day <= max_day):
        return None
    return date(year, month, day)


def _parse_cn_or_int(raw: str) -> int | None:
    if raw.isdigit():
        return int(raw)
    return lex.CN_NUM_MAP.get(raw)


def resolve_chinese_due_date(text: str, reference_date: date) -> date | None:
    """Resolve an explicit or relative Chinese date anchored to ``reference_date`` (local TZ date)."""
    raw = " ".join((text or "").split()).strip()
    if not raw:
        return None

    if m := lex.ISO_DATE_RE.search(raw):
        return _safe_date(int(m.group(1)), int(m.group(2)), int(m.group(3)))

    if m := lex.MONTH_DAY_RE.search(raw):
        month, day = int(m.group(1)), int(m.group(2))
        resolved = _safe_date(reference_date.year, month, day)
        if resolved is None:
            return None
        if resolved < reference_date - timedelta(days=30):
            return _safe_date(reference_date.year + 1, month, day) or resolved
        return resolved

    if m := lex.NEXT_MONTH_DAY_RE.search(raw):
        year = reference_date.year + (1 if reference_date.month == 12 else 0)
        month = 1 if reference_date.month == 12 else reference_date.month + 1
        return _safe_date(year, month, int(m.group(1)))

    this_monday = reference_date - timedelta(days=reference_date.weekday())
    next_monday = this_monday + timedelta(days=7)

    if m := lex.NEXT_WEEKDAY_RE.search(raw):
        return next_monday + timedelta(days=lex.WEEKDAY_MAP[m.group(1)])

    if m := lex.THIS_WEEKDAY_RE.search(raw):
        return this_monday + timedelta(days=lex.WEEKDAY_MAP[m.group(1)])

    if m := lex.BARE_WEEKDAY_RE.search(raw):
        target_wd = lex.WEEKDAY_MAP[m.group(1)]
        delta = (target_wd - reference_date.weekday()) % 7
        return reference_date + timedelta(days=delta if delta > 0 else 7)

    if lex.NEXT_WEEKEND_RE.search(raw):
        return next_monday + timedelta(days=5)

    if lex.THIS_WEEKEND_RE.search(raw):
        sat = this_monday + timedelta(days=5)
        return sat if sat >= reference_date else reference_date

    if m := lex.DAYS_LATER_RE.search(raw):
        days = _parse_cn_or_int(m.group(1))
        if days is not None and 1 <= days <= 365:
            return reference_date + timedelta(days=days)

    if m := lex.DAY_AFTER_TOMORROW_RE.search(raw):
        return reference_date + timedelta(days=3 if m.group(0) == "大后天" else 2)

    if lex.TOMORROW_RE.search(raw):
        return reference_date + timedelta(days=1)

    if lex.TODAY_RE.search(raw):
        return reference_date

    return None


def extract_hook_target(text: str) -> str | None:
    """Extract the person/object target (e.g. '阿姨', '张阿姨', '老爸', '同事') when explicitly present."""
    raw = " ".join((text or "").split()).strip()
    if not raw:
        return None
    # 1) Explicit surname + title first (e.g. "张阿姨", "王老师"), excluding verb prefixes like "陪阿姨".
    if m := lex.TARGET_NAMED_PATTERNS[0].search(raw):
        return m.group(1).strip()[:MAX_HOOK_TARGET_LEN]
    # 2) Exact kinship/role nouns next (so "给老爸寄降压药" -> "老爸", "陪阿姨复查" -> "阿姨").
    for word in lex.TARGET_EXACT_WORDS:
        if word in raw:
            return word[:MAX_HOOK_TARGET_LEN]
    # 3) Nicknames after action verbs (e.g. "找小王", "陪老李") or before "的" (e.g. "小王的复查").
    for pat in lex.TARGET_NAMED_PATTERNS[1:]:
        if m := pat.search(raw):
            candidate = m.group(1).strip()
            if candidate and candidate not in state_lex.NON_NAME_PREFIX_WORDS:
                return candidate[:MAX_HOOK_TARGET_LEN]
    return None


@dataclass(frozen=True)
class DateConstraint:
    """Original scheduled-date constraint extracted from a closure or reschedule clause."""

    exact_date: date | None = None
    bare_weekday: int | None = None
    expected_date: date | None = None


def extract_date_constraint(text: str, reference_date: date) -> DateConstraint | None:
    """Extract a scheduled-date constraint for matching an existing hook (exact date or bare weekday)."""
    raw = " ".join((text or "").split()).strip()
    if not raw:
        return None
    if lex.YESTERDAY_RE.search(raw):
        d = reference_date - timedelta(days=1)
        return DateConstraint(exact_date=d, expected_date=d)
    # Bare weekday (e.g. "周三那条") carries weekday semantics separately from explicit "下周三/12月9日".
    has_explicit = any(
        pat.search(raw)
        for pat in (
            lex.ISO_DATE_RE,
            lex.MONTH_DAY_RE,
            lex.NEXT_MONTH_DAY_RE,
            lex.NEXT_WEEKDAY_RE,
            lex.THIS_WEEKDAY_RE,
            lex.NEXT_WEEKEND_RE,
            lex.THIS_WEEKEND_RE,
            lex.DAYS_LATER_RE,
            lex.DAY_AFTER_TOMORROW_RE,
            lex.TOMORROW_RE,
            lex.TODAY_RE,
        )
    )
    if has_explicit:
        resolved = resolve_chinese_due_date(raw, reference_date)
        return DateConstraint(exact_date=resolved, expected_date=resolved) if resolved else None
    if m := lex.BARE_WEEKDAY_RE.search(raw):
        wd = lex.WEEKDAY_MAP[m.group(1)]
        delta = (wd - reference_date.weekday()) % 7
        return DateConstraint(
            bare_weekday=wd,
            expected_date=reference_date + timedelta(days=delta),
        )
    return None


def hook_matches_date_constraint(due_date: date | None, constraint: DateConstraint) -> int:
    """Return 2 for exact date match, 1 for bare-weekday match, 0 for mismatch."""
    if due_date is None:
        return 0
    if constraint.exact_date is not None:
        return 2 if due_date == constraint.exact_date else 0
    if constraint.bare_weekday is not None:
        if due_date == constraint.expected_date:
            return 2
        if due_date.weekday() == constraint.bare_weekday:
            return 1
    return 0


def extract_closure_date_constraint(text: str, reference_date: date) -> DateConstraint | None:
    """Use an appointment date to identify a hook, leaving execution dates out of the match."""

    def keep_schedule_date(match: re.Match[str]) -> str:
        value = match.group(0)
        before, after = text[: match.start()], text[match.end() :]
        if lex.SCHEDULE_PREFIX_RE.search(before) or lex.SCHEDULE_SUFFIX_RE.match(after):
            return value
        if lex.TODAY_RE.fullmatch(value) or lex.YESTERDAY_RE.fullmatch(value):
            return " "
        return " " if lex.CLOSURE_EVENT_SUFFIX_RE.match(after) else value

    return extract_date_constraint(lex.CLOSURE_DATE_RE.sub(keep_schedule_date, text), reference_date)


def canonical_target(target: str | None) -> str:
    raw = (target or "").strip()
    return lex.TARGET_CANONICAL_ALIASES.get(raw, raw)


def target_match_score(
    hook_target: str | None,
    hook_summary: str,
    clause_target: str | None,
    clause: str,
) -> int:
    """Return 3=exact target, 2=compatible containment, 1=unspecified target, 0=incompatible."""
    if clause_target:
        ct = canonical_target(clause_target)
        if hook_target:
            ht = canonical_target(hook_target)
            if ct == ht:
                return 3
            if ct in ht or ht in ct:
                return 2
            return 0
        if clause_target in hook_summary or ct in hook_summary:
            return 2
        return 0
    if hook_target and lex.SELF_POSSESSIVE_RE.search(clause):
        return 0
    return 1


def matter_tokens(text: str, target: str | None = None) -> set[str]:
    """Extract core matter tokens after stripping target, dates, and closure/reschedule boilerplate."""
    cleaned = " ".join((text or "").split()).strip()
    if target:
        cleaned = cleaned.replace(target, "")
        ct = canonical_target(target)
        if ct and ct != target:
            cleaned = cleaned.replace(ct, "")
    cleaned = lex.DATE_WRAPPER_RE.sub("", cleaned)
    cleaned = lex.YESTERDAY_RE.sub("", cleaned)
    cleaned = lex.MATCH_BOILERPLATE_RE.sub("", cleaned)
    return content_tokens(cleaned)


def matches_unmatched_closure(
    clause: str, reference_date: date, summary: str, target: str | None, due_date: date | None
) -> bool:
    """Match a private close reference to the matter and schedule of an older creation."""
    clause_target = extract_hook_target(clause)
    if canonical_target(clause_target) != canonical_target(target):
        return False
    constraint = extract_closure_date_constraint(clause, reference_date)
    if constraint is None:
        if due_date is not None:
            return False
    elif hook_matches_date_constraint(due_date, constraint) != 2:
        return False
    closed_matter = matter_tokens(clause, clause_target)
    return len(closed_matter) >= 2 and closed_matter == matter_tokens(summary, target)


def split_sentences(text: str) -> list[str]:
    sentences: list[str] = []
    for match in lex.SENTENCE_RE.finditer(text or ""):
        sentence = match.group(0).strip()
        if not sentence:
            continue
        content = sentence.rstrip("。！？!?；;").rstrip()
        terminal = sentence[len(content) :]
        sentences.append(f"{content}？" if "？" in terminal or "?" in terminal else content)
    return sentences


def is_question(text: str) -> bool:
    return bool(lex.QUESTION_CUE_RE.search(text))


def is_hypothetical(text: str) -> bool:
    return bool(lex.HYPOTHETICAL_PREFIX_RE.match(text)) or any(cue in text for cue in state_lex.HYPOTHETICAL_CUES)


def split_independent_clauses(text: str) -> list[str]:
    """Split text into independent matter clauses while keeping openers and trailing modifiers attached."""
    result: list[str] = []
    for sentence in split_sentences(text):
        raw_parts = [p.strip() for p in re.split(r"[，,]+", sentence) if p.strip()]
        if len(raw_parts) <= 1:
            if raw_parts:
                result.append(raw_parts[0])
            continue
        grouped: list[str] = []
        pending_lead: list[str] = []
        for part in raw_parts:
            if lex.CLAUSE_OPENER_ONLY_RE.fullmatch(part):
                pending_lead.append(part)
                continue
            if lex.TRAILING_DEPENDENT_CLAUSE_RE.fullmatch(part) and grouped and not pending_lead:
                grouped[-1] = f"{grouped[-1]}，{part}"
                continue
            if pending_lead:
                grouped.append("，".join([*pending_lead, part]))
                pending_lead.clear()
            else:
                grouped.append(part)
        if pending_lead:
            lead_joined = "，".join(pending_lead)
            if grouped:
                grouped[-1] = f"{grouped[-1]}，{lead_joined}"
            else:
                grouped.append(lead_joined)
        if is_question(sentence):
            grouped = [f"{part}？" if not is_question(part) else part for part in grouped]
        result.extend(grouped)
    return result


def _after_last_contrast(text: str) -> str:
    best_end = -1
    for cue in state_lex.CONTRAST_CUES:
        pos = text.rfind(cue)
        if pos >= 0:
            best_end = max(best_end, pos + len(cue))
    return text[best_end:].strip() if best_end >= 0 else text.strip()


def _has_third_person_subject(prefix: str) -> bool:
    for w in state_lex.THIRD_PERSON_SUBJECTS:
        if w in prefix:
            return True
    for pat in state_lex.PRODUCTIVE_PERSON_PATTERNS:
        for m in pat.finditer(prefix):
            token = m.group(1 if m.lastindex else 0)
            if not any(token.startswith(non_name) for non_name in state_lex.NON_NAME_PREFIX_WORDS):
                return True
    return False


def _has_valid_user_todo_subject(prefix: str, *, strict_residual: bool = False) -> bool:
    raw = prefix.strip()
    if not raw:
        return True
    # Co-actor first-person ("我和同事..." / "我跟朋友...") counts as user intent unless preceded by 3rd person.
    if m := lex.CO_ACTOR_FIRST_PERSON_RE.search(raw):
        before_co = raw[: m.start()].strip()
        if not _has_third_person_subject(before_co):
            return True
    if _has_third_person_subject(raw):
        return False
    has_first = any(w in raw for w in (*state_lex.FIRST_PERSON_SUBJECTS, "咱们", "我们"))
    if has_first and not strict_residual:
        return True
    # Pro-drop (or strict action-only branch) is allowed ONLY when prefix contains solely 1st-person + time/adverbs.
    residual = raw
    if has_first:
        for w in (*state_lex.FIRST_PERSON_SUBJECTS, "咱们", "我们"):
            residual = residual.replace(w, "")
    residual = lex.DATE_WRAPPER_RE.sub("", residual)
    residual = lex.PRODROP_FILLER_RE.sub("", residual)
    residual = re.sub(r"[，,、\s一起]+", "", residual)
    return residual == ""


def is_valid_user_todo_clause(
    clause: str,
    *,
    reference_date: date,
    seg_date: date | None,
) -> bool:
    """True only when ``clause`` expresses explicit, non-negated, user-owned future intent."""
    unquoted = " ".join(state_lex.QUOTED_SPAN_RE.sub("\ufffc", clause or "").split()).strip()
    if not unquoted or is_question(unquoted):
        return False
    effective = _after_last_contrast(unquoted)
    if not effective:
        return False
    if lex.UNQUOTED_REPORT_RE.search(effective):
        return False
    if lex.USER_TODO_CLAUSE_NEGATION_RE.search(effective):
        return False
    if is_hypothetical(effective):
        return False
    if lex.USER_TODO_UNDECIDED_RE.search(effective):
        return False
    if any(cue in effective for cue in state_lex.PAST_TENSE_CUES) and not (
        seg_date is not None and seg_date >= reference_date
    ):
        return False

    # 1) Explicit commitment / intent verbs ("打算/准备/计划/决定/要去/要陪/要给/约了/...").
    for m in lex.USER_TODO_RE.finditer(effective):
        prefix = effective[: m.start()]
        suffix = effective[m.end() :]
        if lex.USER_TODO_NEGATION_BEFORE_RE.search(prefix):
            continue
        if lex.USER_TODO_NEGATION_AFTER_RE.search(suffix[:12]):
            continue
        if _has_valid_user_todo_subject(prefix):
            return True

    # 2) Future date + concrete action verb ONLY with clean user subject, no negation, and non-passive form.
    if seg_date is not None and seg_date >= reference_date:
        for m in lex.USER_TODO_FUTURE_ACTION_RE.finditer(effective):
            prefix = effective[: m.start()]
            suffix = effective[m.end() :]
            if prefix.rstrip().endswith("的"):
                continue
            if lex.USER_TODO_PASSIVE_NOUN_AFTER_RE.search(suffix.lstrip("的 ")):
                continue
            if lex.USER_TODO_NEGATION_BEFORE_RE.search(prefix):
                continue
            if lex.USER_TODO_NEGATION_AFTER_RE.search(suffix[:8]):
                continue
            if _has_valid_user_todo_subject(prefix, strict_residual=True):
                return True
    return False


def _sentence_has_explicit_assistant_promise(sentence: str) -> list[str]:
    """Return explicit assistant commitment clauses from one reply sentence, rejecting suggestions/refusals."""
    s = sentence.strip()
    if not s or is_question(s):
        return []
    if is_hypothetical(s) or lex.ASSISTANT_CONDITIONAL_RE.search(s):
        return []
    has_suggestion = bool(lex.ASSISTANT_SUGGESTION_RE.search(s))
    promises: list[str] = []
    for clause in split_independent_clauses(s):
        if is_question(clause):
            continue
        if lex.ASSISTANT_SUGGESTION_RE.search(clause) or lex.ASSISTANT_REFUSAL_RE.search(clause):
            continue
        m = lex.ASSISTANT_FOLLOWUP_REPLY_RE.search(clause)
        if m is None:
            continue
        if has_suggestion and "我" not in m.group(0):
            continue
        prefix = clause[max(0, m.start() - 8) : m.start()]
        if lex.USER_TODO_NEGATION_BEFORE_RE.search(prefix):
            continue
        promises.append(clause)
    return promises


def has_named_followup_matter(clause: str, cue: re.Pattern[str]) -> bool:
    """Tell a named follow-up apart from a promise with no named matter."""
    tail = cue.sub("", clause, count=1)
    return len(content_tokens(distill_hook_summary(tail, target=None) or "")) >= 2


def extract_assistant_commitments(reply_text: str) -> tuple[list[str], bool]:
    """Return explicit promises and whether the reply is an unqualified generic acceptance."""
    sentences = split_sentences(reply_text)
    if not sentences:
        return [], False
    promises: list[str] = []
    has_refusal = False
    has_suggestion = False
    has_conditional = False
    for sent in sentences:
        if lex.ASSISTANT_REFUSAL_RE.search(sent):
            has_refusal = True
        if lex.ASSISTANT_SUGGESTION_RE.search(sent):
            has_suggestion = True
        if is_hypothetical(sent) or lex.ASSISTANT_CONDITIONAL_RE.search(sent):
            has_conditional = True
        promises.extend(_sentence_has_explicit_assistant_promise(sent))

    first = sentences[0]
    accepted = bool(
        not (promises or has_refusal or has_suggestion or has_conditional)
        and not is_question(first)
        and lex.ASSISTANT_ACCEPT_REMINDER_RE.search(first)
    )
    return promises, accepted


def distill_hook_summary(clause: str, *, target: str | None) -> str | None:
    text = lex.TRAILING_PUNCT_RE.sub("", " ".join((clause or "").split()).strip())
    if not text:
        return None
    # Strip date words and conversational wrapper phrases while keeping target + core action.
    cleaned = lex.DATE_WRAPPER_RE.sub("", text).strip()
    for _ in range(3):
        before = cleaned
        cleaned = lex.SUMMARY_PREFIX_RE.sub("", cleaned).strip()
        cleaned = lex.DATE_WRAPPER_RE.sub("", cleaned).strip()
        if cleaned == before:
            break
    cleaned = lex.TRAILING_PARTICLE_RE.sub("", lex.TRAILING_PUNCT_RE.sub("", cleaned).strip()).strip()
    if len(content_tokens(cleaned)) < 2:
        fallback = lex.TRAILING_PARTICLE_RE.sub("", lex.DATE_WRAPPER_RE.sub("", text).strip()).strip()
        cleaned = fallback if len(content_tokens(fallback)) >= 2 else text
    if target and target not in cleaned and len(cleaned) + len(target) + 1 <= MAX_HOOK_SUMMARY_LEN:
        cleaned = f"{target}：{cleaned}"
    cleaned = clean_one_line(cleaned, MAX_HOOK_SUMMARY_LEN)
    return cleaned if len(content_tokens(cleaned)) >= 2 else None


def build_hook_dedupe_key(summary: str, target: str | None, due_date: date | None) -> str:
    """Build a deterministic normalized key to prevent duplicate open hooks on repeated input."""
    norm_summary = unicodedata.normalize("NFKC", summary or "").casefold()
    tokens = sorted(content_tokens(norm_summary))
    core = "".join(tokens) or re.sub(r"\s+", "", norm_summary)
    norm_target = unicodedata.normalize("NFKC", target or "").casefold().strip()
    date_part = due_date.isoformat() if due_date else "none"
    raw_key = f"{norm_target}|{core}|{date_part}"
    if len(raw_key) <= MAX_HOOK_DEDUPE_KEY_LEN:
        return raw_key
    digest = hashlib.sha256(raw_key.encode("utf-8")).hexdigest()[:24]
    return f"{norm_target[:24]}|{date_part}|{digest}"[:MAX_HOOK_DEDUPE_KEY_LEN]
