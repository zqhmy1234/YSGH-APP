"""C-10 pure domain rules for the cross-day unfinished hooks ledger.

L1 domain module: zero SQLAlchemy / HTTP / app.services imports.

Boundary vs C-11 & C-12:
  - C-11 (invariants): permanent user-confirmed rules (addressing, standing promises, taboos, years).
  - C-12 (state pointer): ephemeral right-now conversation topic, emotional tone, immediate unanswered Q&A.
  - C-10 (unfinished hooks): cross-day open loops that survive topic switches and compaction:
      1. ``user_todo`` (owner=``user``): user explicitly committed/planned to do something;
      2. ``assistant_followup`` (owner=``assistant``): assistant promised to remind/ask/follow up;
      3. ``pending_outcome`` (owner=``shared``): unresolved matter awaiting an outcome
         (interview, medical checkup/review, conflict, etc.).

Whole-item projection budget is shared 1:1 with ``agent/src/agents/prompt_layers.py``:
every rendered outbound block (header + ``\\n\\n`` + lines) is strictly ``<= 300`` chars,
projecting complete items only and never slicing an item mid-sentence.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.domain.chat import _hook_lexicons as lex
from app.domain.chat._hook_parsing import (
    MAX_HOOK_DEDUPE_KEY_LEN,
    MAX_HOOK_EVIDENCE_LEN,
    MAX_HOOK_SUMMARY_LEN,
    MAX_HOOK_TARGET_LEN,
    build_hook_dedupe_key,
    extract_hook_target,
    resolve_chinese_due_date,
)
from app.domain.chat._hook_parsing import clean_one_line as _clean_one_line
from app.domain.chat._hook_parsing import content_tokens as _content_tokens
from app.domain.chat._hook_parsing import distill_hook_summary as _distill_hook_summary

HookKind = Literal["user_todo", "assistant_followup", "pending_outcome"]
HookOwner = Literal["user", "assistant", "shared"]
HookStatus = Literal["open", "completed", "cancelled"]
HookEvidenceSource = Literal["user", "assistant", "both"]

# 与 agent/src/agents/prompt_layers.py 逐字对齐：每轮完整注入块（含标题与空行）严格 <= 300 字。
MAX_UNFINISHED_HOOKS_CHARS = 300
UNFINISHED_HOOKS_HEADER = "【未完成钩子】（跨天未闭环事项，勿压丢；已闭环后撤出）"
MAX_UNFINISHED_HOOKS_DATA_CHARS = MAX_UNFINISHED_HOOKS_CHARS - len(UNFINISHED_HOOKS_HEADER) - 2


class UnfinishedHookItem(BaseModel):
    """Schema-validated snapshot of one unfinished hook record."""

    model_config = ConfigDict(frozen=True)

    id: str
    user_id: str
    conversation_id: str | None = None
    kind: HookKind
    owner: HookOwner
    status: HookStatus = "open"
    summary: str
    target: str | None = None
    due_date: date | None = None
    dedupe_key: str
    evidence_source: HookEvidenceSource
    evidence_text: str
    source_user_message_id: str | None = None
    source_reply_message_id: str | None = None
    mention_count: int = 1
    close_reason: str | None = None
    closed_at: datetime | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


class HookCandidate(BaseModel):
    """Evidence-backed open hook extracted from one committed turn."""

    model_config = ConfigDict(frozen=True)

    kind: HookKind
    owner: HookOwner
    summary: str
    target: str | None = None
    due_date: date | None = None
    dedupe_key: str
    evidence_source: HookEvidenceSource
    evidence_text: str


class HookClosureDecision(BaseModel):
    """Explicit completion or cancellation decision matched against an open hook."""

    model_config = ConfigDict(frozen=True)

    hook_id: str
    status: Literal["completed", "cancelled"]
    reason: str


class HookRescheduleDecision(BaseModel):
    """Explicit due-date update matched against an open hook."""

    model_config = ConfigDict(frozen=True)

    hook_id: str
    due_date: date
    evidence_text: str


class HookTurnInput(BaseModel):
    """Committed turn facts evaluated for C-10 hook extraction and closure."""

    model_config = ConfigDict(frozen=True)

    user_text: str = Field(..., min_length=1)
    reply_text: str = Field(..., min_length=1)
    reference_date: date
    user_message_id: str | None = None
    reply_message_id: str | None = None


class HookTurnPlan(BaseModel):
    """Deterministic ledger mutations derived from one committed turn."""

    model_config = ConfigDict(frozen=True)

    candidates: tuple[HookCandidate, ...] = ()
    closures: tuple[HookClosureDecision, ...] = ()
    reschedules: tuple[HookRescheduleDecision, ...] = ()


def _target_compatible(a: str | None, b: str | None) -> bool:
    if not a or not b:
        return True
    na, nb = a.strip(), b.strip()
    return na == nb or na in nb or nb in na


def hooks_are_duplicates(existing: UnfinishedHookItem, candidate: HookCandidate) -> bool:
    """True when ``candidate`` refers to the same open loop as ``existing``."""
    if existing.dedupe_key == candidate.dedupe_key:
        return True
    if not _target_compatible(existing.target, candidate.target):
        return False
    if existing.due_date and candidate.due_date and existing.due_date != candidate.due_date:
        return False
    ta, tb = _content_tokens(existing.summary), _content_tokens(candidate.summary)
    if not ta or not tb:
        return False
    shared = len(ta & tb)
    min_ratio = shared / min(len(ta), len(tb))
    return shared >= 2 and min_ratio >= 0.6


def _match_unnegated(pattern: re.Pattern[str], text: str) -> re.Match[str] | None:
    for m in pattern.finditer(text):
        prefix = text[max(0, m.start() - 6) : m.start()]
        if lex.NEGATED_CLOSER_RE.search(prefix):
            continue
        return m
    return None


def _hook_matches_clause(hook: UnfinishedHookItem, clause: str, *, single_open: bool) -> bool:
    ta, tb = _content_tokens(hook.summary), _content_tokens(clause)
    shared = len(ta & tb)
    if hook.target and hook.target in clause and shared >= 1:
        return True
    if shared >= 2:
        return True
    if ta and shared >= 1 and (shared / min(len(ta), max(1, len(tb)))) >= 0.5:
        return True
    single_refs = ("那件事", "这件事", "那个事", "这个事", "不用提醒", "别提醒", "已经搞定", "已经办完")
    if single_open and any(ref in clause for ref in single_refs):
        return True
    return False


def _extract_closures_and_reschedules(
    open_hooks: list[UnfinishedHookItem],
    user_text: str,
    reference_date: date,
) -> tuple[list[HookClosureDecision], list[HookRescheduleDecision], set[str]]:
    if not open_hooks:
        return [], [], set()
    closures: list[HookClosureDecision] = []
    reschedules: list[HookRescheduleDecision] = []
    closed_ids: set[str] = set()
    rescheduled_ids: set[str] = set()
    single_open = len(open_hooks) == 1

    for seg in (s.strip() for s in lex.SENTENCE_SPLIT_RE.split(user_text) if s.strip()):
        cancel_m = _match_unnegated(lex.CANCELLATION_CUE_RE, seg)
        complete_m = _match_unnegated(lex.COMPLETION_CUE_RE, seg)
        resched_m = lex.RESCHEDULE_CUE_RE.search(seg)

        if resched_m and not cancel_m:
            new_date = resolve_chinese_due_date(seg[resched_m.start() :], reference_date)
            if new_date is not None:
                for hook in open_hooks:
                    if hook.id not in rescheduled_ids and _hook_matches_clause(hook, seg, single_open=single_open):
                        reschedules.append(
                            HookRescheduleDecision(
                                hook_id=hook.id,
                                due_date=new_date,
                                evidence_text=_clean_one_line(seg, MAX_HOOK_EVIDENCE_LEN),
                            )
                        )
                        rescheduled_ids.add(hook.id)
                continue

        target_status: Literal["completed", "cancelled"] | None = None
        if cancel_m is not None:
            target_status = "cancelled"
        elif complete_m is not None:
            target_status = "completed"
        if target_status is None:
            continue

        for hook in open_hooks:
            if hook.id in closed_ids:
                continue
            if _hook_matches_clause(hook, seg, single_open=single_open):
                closures.append(
                    HookClosureDecision(
                        hook_id=hook.id,
                        status=target_status,
                        reason=_clean_one_line(seg, 120),
                    )
                )
                closed_ids.add(hook.id)

    return closures, reschedules, closed_ids | rescheduled_ids


def _make_candidate(
    *,
    kind: HookKind,
    clause: str,
    evidence_source: HookEvidenceSource,
    reference_date: date,
    fallback_date: date | None = None,
    fallback_target: str | None = None,
) -> HookCandidate | None:
    target = extract_hook_target(clause) or fallback_target
    due_date = resolve_chinese_due_date(clause, reference_date) or fallback_date
    summary = _distill_hook_summary(clause, target=target)
    if not summary:
        return None
    owner: HookOwner = lex.KIND_OWNERS[kind]  # type: ignore[assignment]
    return HookCandidate(
        kind=kind,
        owner=owner,
        summary=summary,
        target=target,
        due_date=due_date,
        dedupe_key=build_hook_dedupe_key(summary, target, due_date),
        evidence_source=evidence_source,
        evidence_text=_clean_one_line(clause, MAX_HOOK_EVIDENCE_LEN),
    )


def _merge_turn_candidates(raw_candidates: list[HookCandidate]) -> list[HookCandidate]:
    """Deduplicate within the same turn (e.g. user asks + assistant confirms the exact same hook)."""
    merged: list[HookCandidate] = []
    for cand in raw_candidates:
        matched_idx: int | None = None
        for idx, prev in enumerate(merged):
            pseudo = UnfinishedHookItem(
                id=str(idx),
                user_id="tmp",
                kind=prev.kind,
                owner=prev.owner,
                summary=prev.summary,
                target=prev.target,
                due_date=prev.due_date,
                dedupe_key=prev.dedupe_key,
                evidence_source=prev.evidence_source,
                evidence_text=prev.evidence_text,
            )
            if hooks_are_duplicates(pseudo, cand):
                matched_idx = idx
                break
        if matched_idx is None:
            merged.append(cand)
            continue
        prev = merged[matched_idx]
        # Prefer assistant_followup if either side establishes an explicit follow-up commitment.
        next_kind: HookKind = (
            "assistant_followup"
            if "assistant_followup" in (prev.kind, cand.kind)
            else prev.kind
        )
        next_owner: HookOwner = lex.KIND_OWNERS[next_kind]  # type: ignore[assignment]
        next_due = prev.due_date or cand.due_date
        next_target = prev.target or cand.target
        next_summary = (
            cand.summary
            if next_kind == "assistant_followup" and cand.kind == "assistant_followup"
            else prev.summary
        )
        next_source: HookEvidenceSource = (
            "both" if prev.evidence_source != cand.evidence_source else prev.evidence_source
        )
        best_evidence = prev.evidence_text if len(prev.evidence_text) >= len(cand.evidence_text) else cand.evidence_text
        merged[matched_idx] = HookCandidate(
            kind=next_kind,
            owner=next_owner,
            summary=next_summary,
            target=next_target,
            due_date=next_due,
            dedupe_key=build_hook_dedupe_key(next_summary, next_target, next_due),
            evidence_source=next_source,
            evidence_text=best_evidence,
        )
    return merged


def extract_turn_hook_plan(
    open_hooks: Iterable[UnfinishedHookItem],
    turn: HookTurnInput,
) -> HookTurnPlan:
    """Extract closures, reschedules, and new/updated open hook candidates from one valid turn."""
    existing = [h for h in open_hooks if h.status == "open"]
    user_text = " ".join((turn.user_text or "").split()).strip()
    reply_text = " ".join((turn.reply_text or "").split()).strip()

    closures, reschedules, touched_ids = _extract_closures_and_reschedules(
        existing, user_text, turn.reference_date
    )

    user_date_hint = resolve_chinese_due_date(user_text, turn.reference_date)
    user_target_hint = extract_hook_target(user_text)
    assistant_refused = bool(lex.ASSISTANT_REFUSAL_RE.search(reply_text))

    candidates: list[HookCandidate] = []

    # 1) User-side extraction: pending outcomes, explicit reminder requests, and user commitments.
    for seg in (s.strip() for s in lex.SENTENCE_SPLIT_RE.split(user_text) if s.strip()):
        if _match_unnegated(lex.ALREADY_CLOSED_RE, seg) or lex.RESCHEDULE_CUE_RE.search(seg):
            continue
        seg_date = resolve_chinese_due_date(seg, turn.reference_date)
        seg_target = extract_hook_target(seg)

        if lex.USER_REMINDER_REQUEST_RE.search(seg):
            if not assistant_refused:
                if cand := _make_candidate(
                    kind="assistant_followup",
                    clause=seg,
                    evidence_source="user",
                    reference_date=turn.reference_date,
                    fallback_date=seg_date,
                    fallback_target=seg_target,
                ):
                    candidates.append(cand)
            continue

        if lex.PENDING_OUTCOME_RE.search(seg):
            if cand := _make_candidate(
                kind="pending_outcome",
                clause=seg,
                evidence_source="user",
                reference_date=turn.reference_date,
                fallback_date=seg_date,
                fallback_target=seg_target,
            ):
                candidates.append(cand)
            continue

        is_question_only = seg.endswith(("?", "？", "吗"))
        if not is_question_only and (
            lex.USER_TODO_RE.search(seg)
            or (seg_date is not None and seg_date >= turn.reference_date and lex.USER_TODO_FUTURE_ACTION_RE.search(seg))
        ):
            if cand := _make_candidate(
                kind="user_todo",
                clause=seg,
                evidence_source="user",
                reference_date=turn.reference_date,
                fallback_date=seg_date,
                fallback_target=seg_target,
            ):
                candidates.append(cand)

    # 2) Assistant-side extraction: explicit follow-up / reminder promises only.
    if not assistant_refused:
        for seg in (s.strip() for s in lex.SENTENCE_SPLIT_RE.split(reply_text) if s.strip()):
            if seg.endswith(("?", "？")) or not lex.ASSISTANT_FOLLOWUP_REPLY_RE.search(seg):
                continue
            if cand := _make_candidate(
                kind="assistant_followup",
                clause=seg,
                evidence_source="assistant",
                reference_date=turn.reference_date,
                fallback_date=user_date_hint,
                fallback_target=user_target_hint,
            ):
                candidates.append(cand)

    merged_candidates = _merge_turn_candidates(candidates)
    # Never re-open a hook that was just closed in this exact turn.
    if touched_ids:
        closed_hooks = [h for h in existing if h.id in {c.hook_id for c in closures}]
        merged_candidates = [
            cand
            for cand in merged_candidates
            if not any(hooks_are_duplicates(closed, cand) for closed in closed_hooks)
        ]

    return HookTurnPlan(
        candidates=tuple(merged_candidates),
        closures=tuple(closures),
        reschedules=tuple(reschedules),
    )


def _sort_open_hooks(items: Iterable[UnfinishedHookItem]) -> list[UnfinishedHookItem]:
    """Deterministic priority: dated hooks earliest-first, then undated hooks newest-first."""
    open_only = [h for h in items if h.status == "open"]
    dated = sorted(
        (h for h in open_only if h.due_date is not None),
        key=lambda h: (h.due_date or date.max, -(h.updated_at.timestamp() if h.updated_at else 0.0), h.id),
    )
    undated = sorted(
        (h for h in open_only if h.due_date is None),
        key=lambda h: (-(h.updated_at.timestamp() if h.updated_at else 0.0), h.id),
    )
    return dated + undated


def format_hook_prompt_line(item: UnfinishedHookItem | Mapping[str, Any]) -> str:
    """Format one open hook into a compact, complete single line (shared 1:1 with Agent)."""
    if isinstance(item, UnfinishedHookItem):
        kind = item.kind
        summary = _clean_one_line(item.summary, MAX_HOOK_SUMMARY_LEN)
        target = _clean_one_line(item.target, MAX_HOOK_TARGET_LEN) if item.target else ""
        due_str = item.due_date.isoformat() if item.due_date else ""
    else:
        kind = str(item.get("kind") or "user_todo")
        summary = _clean_one_line(item.get("summary"), MAX_HOOK_SUMMARY_LEN)
        target = _clean_one_line(item.get("target"), MAX_HOOK_TARGET_LEN)
        raw_due = item.get("due_date")
        due_str = raw_due.isoformat() if isinstance(raw_due, date) else _clean_one_line(raw_due, 16)
    if not summary:
        return ""
    label = lex.KIND_LABELS.get(kind, "待跟进")
    body = summary if (not target or target in summary) else f"{target}：{summary}"
    date_part = f"{due_str} " if due_str else ""
    return f"- [{label}] {date_part}{body}"


def project_unfinished_hooks(
    items: Iterable[UnfinishedHookItem],
    *,
    data_limit: int = MAX_UNFINISHED_HOOKS_DATA_CHARS,
) -> tuple[UnfinishedHookItem, ...]:
    """Whole-item budget projection: keeps only complete items that fit within ``data_limit``."""
    fitted: list[UnfinishedHookItem] = []
    used = 0
    for hook in _sort_open_hooks(items):
        line = format_hook_prompt_line(hook)
        if not line:
            continue
        sep = 1 if fitted else 0
        if used + sep + len(line) > data_limit:
            break
        fitted.append(hook)
        used += sep + len(line)
    return tuple(fitted)


def render_unfinished_hooks_block(
    items: Iterable[UnfinishedHookItem],
    *,
    data_limit: int = MAX_UNFINISHED_HOOKS_DATA_CHARS,
) -> str:
    """Render full C-10 block (header + whole items) strictly ``<= MAX_UNFINISHED_HOOKS_CHARS``."""
    projected = project_unfinished_hooks(items, data_limit=data_limit)
    if not projected:
        return ""
    body = "\n".join(format_hook_prompt_line(h) for h in projected)
    return f"{UNFINISHED_HOOKS_HEADER}\n\n{body}"


__all__ = [
    "HookCandidate",
    "HookClosureDecision",
    "HookEvidenceSource",
    "HookKind",
    "HookOwner",
    "HookRescheduleDecision",
    "HookStatus",
    "HookTurnInput",
    "HookTurnPlan",
    "MAX_HOOK_DEDUPE_KEY_LEN",
    "MAX_HOOK_EVIDENCE_LEN",
    "MAX_HOOK_SUMMARY_LEN",
    "MAX_HOOK_TARGET_LEN",
    "MAX_UNFINISHED_HOOKS_CHARS",
    "MAX_UNFINISHED_HOOKS_DATA_CHARS",
    "UNFINISHED_HOOKS_HEADER",
    "UnfinishedHookItem",
    "build_hook_dedupe_key",
    "extract_hook_target",
    "extract_turn_hook_plan",
    "format_hook_prompt_line",
    "hooks_are_duplicates",
    "project_unfinished_hooks",
    "render_unfinished_hooks_block",
    "resolve_chinese_due_date",
]
