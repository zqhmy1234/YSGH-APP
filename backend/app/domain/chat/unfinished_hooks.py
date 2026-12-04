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
    DateConstraint,
    build_hook_dedupe_key,
    canonical_target,
    extract_assistant_commitments,
    extract_closure_date_constraint,
    extract_date_constraint,
    extract_hook_target,
    has_named_followup_matter,
    hook_matches_date_constraint,
    is_hypothetical,
    is_question,
    is_valid_user_todo_clause,
    resolve_chinese_due_date,
    split_independent_clauses,
    split_sentences,
    target_match_score,
)
from app.domain.chat._hook_parsing import clean_one_line as _clean_one_line
from app.domain.chat._hook_parsing import distill_hook_summary as _distill_hook_summary
from app.domain.chat._hook_parsing import matter_tokens as _matter_tokens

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
    user_edited: bool = False
    user_edited_at: datetime | None = None
    version: int = 1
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
    turn_seq: int = 0
    turn_at: datetime | None = None


class HookTurnPlan(BaseModel):
    """Deterministic ledger mutations derived from one committed turn."""

    model_config = ConfigDict(frozen=True)

    candidates: tuple[HookCandidate, ...] = ()
    closures: tuple[HookClosureDecision, ...] = ()
    reschedules: tuple[HookRescheduleDecision, ...] = ()
    unmatched_closures: tuple[str, ...] = ()


def _target_compatible(a: str | None, b: str | None) -> bool:
    if not a or not b:
        return True
    na, nb = canonical_target(a), canonical_target(b)
    return na == nb or na in nb or nb in na


def hooks_are_duplicates(existing: UnfinishedHookItem | HookCandidate, candidate: HookCandidate) -> bool:
    """True when ``candidate`` refers to the same open loop as ``existing``."""
    if existing.dedupe_key == candidate.dedupe_key:
        return True
    if not _target_compatible(existing.target, candidate.target):
        return False
    if existing.due_date and candidate.due_date and existing.due_date != candidate.due_date:
        return False
    ta = _matter_tokens(existing.summary, existing.target)
    tb = _matter_tokens(candidate.summary, candidate.target)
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


def _select_unique_matching_hook(
    open_hooks: list[UnfinishedHookItem],
    clause: str,
    *,
    orig_date: DateConstraint | None,
    single_open: bool,
) -> UnfinishedHookItem | None:
    """Return the uniquely matched open hook by target, matter, and original date; ``None`` if ambiguous."""
    clause_target = extract_hook_target(clause)
    clause_matter = _matter_tokens(clause, clause_target)
    single_refs = ("那件事", "这件事", "那个事", "这个事", "不用提醒", "别提醒", "已经搞定", "已经办完")
    has_single_ref = single_open and any(ref in clause for ref in single_refs)

    scored: list[tuple[int, int, UnfinishedHookItem]] = []
    for hook in open_hooks:
        t_score = target_match_score(hook.target, hook.summary, clause_target, clause)
        if t_score == 0:
            continue
        d_score = 0
        if orig_date is not None:
            d_score = hook_matches_date_constraint(hook.due_date, orig_date)
            if d_score == 0:
                continue

        if clause_matter:
            hook_matter = _matter_tokens(hook.summary, hook.target)
            shared = len(hook_matter & clause_matter)
            if not (
                shared >= 2
                or (hook_matter and shared >= 1 and (shared / min(len(hook_matter), len(clause_matter))) >= 0.5)
            ):
                continue
        elif orig_date is None and not has_single_ref:
            continue

        scored.append((t_score, d_score, hook))

    if not scored:
        return None
    if len(scored) == 1:
        return scored[0][2]

    max_t = max(item[0] for item in scored)
    narrowed = [item for item in scored if item[0] == max_t]
    if len(narrowed) == 1:
        return narrowed[0][2]
    max_d = max(item[1] for item in narrowed)
    narrowed = [item for item in narrowed if item[1] == max_d]
    if len(narrowed) == 1:
        return narrowed[0][2]
    # Multiple hooks still match without disambiguation -> retain original records untouched.
    return None


def _extract_closures_and_reschedules(
    open_hooks: list[UnfinishedHookItem],
    user_text: str,
    reference_date: date,
) -> tuple[list[HookClosureDecision], list[HookRescheduleDecision], list[str]]:
    closures: list[HookClosureDecision] = []
    reschedules: list[HookRescheduleDecision] = []
    unmatched_closures: list[str] = []
    closed_ids: set[str] = set()
    rescheduled_ids: set[str] = set()
    single_open = len(open_hooks) == 1

    for sentence in split_sentences(user_text):
        if is_question(sentence) or is_hypothetical(sentence):
            continue
        touched_in_sentence = False
        for seg in split_independent_clauses(sentence):
            cancel_m = _match_unnegated(lex.CANCELLATION_CUE_RE, seg)
            complete_m = _match_unnegated(lex.COMPLETION_CUE_RE, seg)
            resched_m = _match_unnegated(lex.RESCHEDULE_CUE_RE, seg)

            if resched_m and not cancel_m:
                before_cue = seg[: resched_m.start()].strip()
                if lex.NEGATED_RESCHEDULE_RE.search(before_cue):
                    continue
                after_cue = seg[resched_m.start() :].strip()
                new_date = resolve_chinese_due_date(after_cue, reference_date)
                if new_date is not None:
                    orig_date = extract_date_constraint(before_cue, reference_date)
                    match_clause = before_cue
                    if not _matter_tokens(before_cue, extract_hook_target(before_cue)) and orig_date is None:
                        after_tail = lex.DATE_WRAPPER_RE.sub("", after_cue[len(resched_m.group(0)) :]).strip()
                        if after_tail:
                            match_clause = f"{before_cue} {after_tail}".strip()
                    pool = [h for h in open_hooks if h.id not in rescheduled_ids and h.id not in closed_ids]
                    matched = _select_unique_matching_hook(
                        pool,
                        match_clause,
                        orig_date=orig_date,
                        single_open=single_open and not touched_in_sentence,
                    )
                    if matched is not None:
                        reschedules.append(
                            HookRescheduleDecision(
                                hook_id=matched.id,
                                due_date=new_date,
                                evidence_text=_clean_one_line(seg, MAX_HOOK_EVIDENCE_LEN),
                            )
                        )
                        rescheduled_ids.add(matched.id)
                        touched_in_sentence = True
                continue

            target_status: Literal["completed", "cancelled"] | None = None
            if cancel_m is not None:
                target_status = "cancelled"
            elif complete_m is not None:
                target_status = "completed"
            if target_status is None:
                continue

            orig_date = extract_closure_date_constraint(seg, reference_date)
            pool = [h for h in open_hooks if h.id not in closed_ids]
            matched = _select_unique_matching_hook(
                pool,
                seg,
                orig_date=orig_date,
                single_open=single_open and not touched_in_sentence,
            )
            if matched is not None:
                closures.append(
                    HookClosureDecision(
                        hook_id=matched.id,
                        status=target_status,
                        reason=_clean_one_line(seg, 120),
                    )
                )
                closed_ids.add(matched.id)
                touched_in_sentence = True
            elif len(_matter_tokens(seg, extract_hook_target(seg))) >= 2:
                unmatched_closures.append(_clean_one_line(seg, MAX_HOOK_EVIDENCE_LEN))

    return closures, reschedules, unmatched_closures


def _make_candidate(
    *,
    kind: HookKind,
    clause: str,
    evidence_source: HookEvidenceSource,
    reference_date: date,
) -> HookCandidate | None:
    target = extract_hook_target(clause)
    due_date = resolve_chinese_due_date(clause, reference_date)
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
            if hooks_are_duplicates(prev, cand):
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


def _accepted_reminders(
    requests: list[HookCandidate], reply: str, reference_date: date
) -> list[HookCandidate]:
    promises, generic_acceptance = extract_assistant_commitments(reply)
    accepted: list[HookCandidate] = []
    if generic_acceptance and len(requests) == 1:
        accepted.append(requests[0].model_copy(update={"evidence_source": "both"}))
    for seg in promises:
        if not has_named_followup_matter(seg, lex.ASSISTANT_FOLLOWUP_REPLY_RE):
            if len(promises) == len(requests) == 1:
                accepted.append(requests[0].model_copy(update={"evidence_source": "both"}))
            continue
        promise = _make_candidate(
            kind="assistant_followup", clause=seg, evidence_source="assistant", reference_date=reference_date
        )
        if promise is None:
            continue
        matches = [req for req in requests if hooks_are_duplicates(req, promise)]
        if len(matches) == 1:
            accepted.append(matches[0].model_copy(update={"evidence_source": "both"}))
        elif not matches:
            accepted.append(promise)
    return accepted


def extract_turn_hook_plan(
    open_hooks: Iterable[UnfinishedHookItem],
    turn: HookTurnInput,
) -> HookTurnPlan:
    """Extract closures, reschedules, and new/updated open hook candidates from one valid turn."""
    existing = [h for h in open_hooks if h.status == "open"]
    closures, reschedules, unmatched_closures = _extract_closures_and_reschedules(
        existing, turn.user_text, turn.reference_date
    )

    candidates: list[HookCandidate] = []
    requests: list[HookCandidate] = []

    user_clauses = [
        seg
        for sentence in split_sentences(turn.user_text) if not is_hypothetical(sentence)
        for seg in split_independent_clauses(sentence)
    ]
    for seg in user_clauses:
        if _match_unnegated(lex.ALREADY_CLOSED_RE, seg) or lex.RESCHEDULE_CUE_RE.search(seg):
            continue
        seg_date = resolve_chinese_due_date(seg, turn.reference_date)
        if _match_unnegated(lex.USER_REMINDER_REQUEST_RE, seg):
            if not has_named_followup_matter(seg, lex.USER_REMINDER_REQUEST_RE):
                continue
            kind: HookKind = "assistant_followup"
        elif is_question(seg):
            continue
        elif lex.PENDING_OUTCOME_RE.search(seg):
            kind = "pending_outcome"
        elif is_valid_user_todo_clause(seg, reference_date=turn.reference_date, seg_date=seg_date):
            kind = "user_todo"
        else:
            continue
        if cand := _make_candidate(
            kind=kind, clause=seg, evidence_source="user", reference_date=turn.reference_date
        ):
            (requests if kind == "assistant_followup" else candidates).append(cand)
    candidates.extend(_accepted_reminders(requests, turn.reply_text, turn.reference_date))
    merged_candidates = _merge_turn_candidates(candidates)
    # Never re-open a hook that was just closed in this exact turn.
    if closures:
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
        unmatched_closures=tuple(unmatched_closures),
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
