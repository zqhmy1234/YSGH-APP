"""Pure text/date/target/dedupe helpers for C-10 unfinished hooks (L1 domain)."""

from __future__ import annotations

import calendar
import hashlib
import re
import unicodedata
from datetime import date, timedelta
from typing import Any

from app.domain.chat import _hook_lexicons as lex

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
    # 3) Nicknames after action verbs (e.g. "找小王", "陪老李").
    if m := lex.TARGET_NAMED_PATTERNS[1].search(raw):
        candidate = m.group(1).strip()
        if candidate and candidate not in {"小事", "大事", "老是"}:
            return candidate[:MAX_HOOK_TARGET_LEN]
    return None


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
