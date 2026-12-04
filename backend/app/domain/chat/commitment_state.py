"""C-09 pure domain rules for the user-editable commitment state layer.

L1 domain module: zero SQLAlchemy / HTTP / app.services imports.

Authority & Boundary vs C-10 / C-11 / C-12:
  - C-11 (user_context_invariants): permanent addressing / standing promises / taboos / relationship years.
  - C-12 (chat_state_pointers): ephemeral right-now conversation topic / emotional tone / unanswered Q&A.
  - C-10 (chat_unfinished_hooks): individual cross-day todos, assistant follow-ups, and pending outcomes.
  - C-09 (chat_commitment_states): user-confirmed mutual agreements and status note, plus a unified
    user-editable view referencing C-10 open/closed facts and C-11 standing promises WITHOUT duplicating
    their text in outbound prompt injection.

Whole-item outbound projection budget is shared 1:1 with ``agent/src/agents/prompt_layers.py``:
every rendered outbound block (header + ``\\n\\n`` + data) is strictly ``<= 400`` chars,
projecting complete agreement items only and never slicing an item mid-sentence.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.domain.chat.unfinished_hooks import (
    MAX_HOOK_SUMMARY_LEN,
    MAX_HOOK_TARGET_LEN,
    HookKind,
    HookStatus,
)

MAX_COMMITMENT_STATE_CHARS = 400
COMMITMENT_STATE_HEADER = (
    "【约定状态】（用户可查可改；与旧对话、旧摘要或自动推断冲突时，以本层和未完成钩子为准）"
)
MAX_COMMITMENT_STATE_DATA_CHARS = MAX_COMMITMENT_STATE_CHARS - len(COMMITMENT_STATE_HEADER) - 2

MAX_AGREEMENT_ITEM_LEN = 80
MAX_AGREEMENT_ITEMS = 12
MAX_STATUS_NOTE_LEN = 120

CommitmentSource = Literal["user", "derived", "empty"]
AgreementItemStr = Annotated[str, StringConstraints(max_length=MAX_AGREEMENT_ITEM_LEN)]


def _clean_one_line(value: Any, limit: int) -> str:
    return " ".join(str(value or "").split()).strip()[:limit]


def _norm_key(value: str) -> str:
    return unicodedata.normalize("NFKC", value or "").strip().casefold()


def normalize_agreements(
    items: Iterable[Any] | None,
    *,
    max_items: int = MAX_AGREEMENT_ITEMS,
) -> tuple[str, ...]:
    """Normalize, single-line trim, and deduplicate user agreement strings preserving order."""
    out: list[str] = []
    seen: set[str] = set()
    for raw in items or ():
        text = _clean_one_line(raw, MAX_AGREEMENT_ITEM_LEN)
        if not text:
            continue
        key = _norm_key(text)
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(text)
        if len(out) >= max_items:
            break
    return tuple(out)


def normalize_status_note(value: Any) -> str | None:
    cleaned = _clean_one_line(value, MAX_STATUS_NOTE_LEN)
    return cleaned or None


def dedupe_agreements_against_promises(
    agreements: Iterable[str],
    standing_promises: Iterable[str] | None,
) -> tuple[str, ...]:
    """Exclude C-09 agreements already present in C-11 standing promises to prevent duplicate injection."""
    promise_keys = {
        key
        for raw in (standing_promises or ())
        if (key := _norm_key(_clean_one_line(raw, MAX_AGREEMENT_ITEM_LEN)))
    }
    if not promise_keys:
        return normalize_agreements(agreements)
    return tuple(item for item in normalize_agreements(agreements) if _norm_key(item) not in promise_keys)


class CommitmentStateUpdate(BaseModel):
    """Validated user write payload for C-09 mutual agreements and optional status note."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    agreements: tuple[AgreementItemStr, ...] = Field(default=(), max_length=MAX_AGREEMENT_ITEMS)
    status_note: str | None = Field(default=None, max_length=MAX_STATUS_NOTE_LEN)


class CommitmentItemCreate(BaseModel):
    """User-authored commitment item written directly to the authoritative C-10 ledger."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: HookKind = "user_todo"
    summary: str = Field(..., min_length=1, max_length=MAX_HOOK_SUMMARY_LEN)
    target: str | None = Field(default=None, max_length=MAX_HOOK_TARGET_LEN)
    due_date: date | None = None


class CommitmentItemPatch(BaseModel):
    """User correction for an existing commitment item (wins over automatic extraction)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: HookKind | None = None
    summary: str | None = Field(default=None, min_length=1, max_length=MAX_HOOK_SUMMARY_LEN)
    target: str | None = Field(default=None, max_length=MAX_HOOK_TARGET_LEN)
    due_date: date | None = None
    status: HookStatus | None = None
    close_reason: str | None = Field(default=None, max_length=120)


@dataclass(frozen=True)
class CommitmentStateSnapshot:
    """User-owned C-09 mutual commitment record."""

    user_id: str
    agreements: tuple[str, ...]
    status_note: str | None
    version: int
    user_edited_at: datetime | None
    updated_at: datetime | None
    source: Literal["user", "empty"]


def empty_commitment_state(user_id: str) -> CommitmentStateSnapshot:
    return CommitmentStateSnapshot(
        user_id=user_id,
        agreements=(),
        status_note=None,
        version=0,
        user_edited_at=None,
        updated_at=None,
        source="empty",
    )


def _counts_summary_line(
    user_todo_count: int,
    assistant_followup_count: int,
    pending_outcome_count: int,
) -> str:
    u = max(0, int(user_todo_count))
    a = max(0, int(assistant_followup_count))
    p = max(0, int(pending_outcome_count))
    if u + a + p == 0:
        return "待办与悬决：当前无未完成事项（已关闭项已撤出）"
    return (
        f"待办与悬决：用户待办 {u} 项 / 助手答应跟进 {a} 项 / 悬着未决 {p} 项"
        "（明细见【未完成钩子】，不重复展开）"
    )


def project_commitment_state(
    agreements: Iterable[str],
    status_note: str | None,
    *,
    user_todo_count: int = 0,
    assistant_followup_count: int = 0,
    pending_outcome_count: int = 0,
    standing_promises: Iterable[str] | None = None,
    data_limit: int = MAX_COMMITMENT_STATE_DATA_CHARS,
) -> tuple[tuple[str, ...], str | None, str]:
    """Whole-item projection within ``data_limit`` (shared 1:1 with Agent ``prompt_layers``).

    Priority:
      1. C-10 open-counts reference line (always kept so model sees open/closed state consistently);
      2. Deduplicated C-09 mutual agreements (complete items only, never sliced mid-sentence);
      3. Optional user status_note (included when it fits whole within remaining budget).
    """
    unique_agreements = dedupe_agreements_against_promises(agreements, standing_promises)
    note = normalize_status_note(status_note)
    counts_line = _counts_summary_line(user_todo_count, assistant_followup_count, pending_outcome_count)

    # Reserve counts_line + separator so counts are never dropped.
    reserved = len(counts_line) + 1
    remaining = max(0, data_limit - reserved)

    fitted_agreements: list[str] = []
    if unique_agreements:
        header = "双方约定："
        used = len(header)
        for item in unique_agreements:
            line = f"- {item}"
            if used + 1 + len(line) > remaining:
                break
            fitted_agreements.append(item)
            used += 1 + len(line)
        agreements_block_len = used if fitted_agreements else len("双方约定：暂无")
    else:
        agreements_block_len = len("双方约定：暂无")

    fitted_note: str | None = None
    if note:
        note_line = f"当前状态：{note}"
        if agreements_block_len + 1 + len(note_line) <= remaining:
            fitted_note = note

    return tuple(fitted_agreements), fitted_note, counts_line


def render_commitment_state_data(
    state: Mapping[str, Any] | None,
    *,
    standing_promises: Iterable[str] | None = None,
    limit: int = MAX_COMMITMENT_STATE_DATA_CHARS,
) -> str:
    """Render C-09 data block strictly ``<= limit`` chars (whole items only)."""
    if state is None:
        return ""
    raw_agreements = state.get("agreements") or ()
    agreements = raw_agreements if isinstance(raw_agreements, (list, tuple)) else ()
    fitted_agreements, fitted_note, counts_line = project_commitment_state(
        agreements,
        state.get("status_note"),
        user_todo_count=int(state.get("user_todo_count") or 0),
        assistant_followup_count=int(state.get("assistant_followup_count") or 0),
        pending_outcome_count=int(state.get("pending_outcome_count") or 0),
        standing_promises=standing_promises,
        data_limit=limit,
    )
    parts: list[str] = []
    if fitted_agreements:
        parts.append("双方约定：\n" + "\n".join(f"- {item}" for item in fitted_agreements))
    else:
        parts.append("双方约定：暂无")
    if fitted_note:
        parts.append(f"当前状态：{fitted_note}")
    parts.append(counts_line)
    return "\n".join(parts)


def render_commitment_state_block(
    state: Mapping[str, Any] | None,
    *,
    standing_promises: Iterable[str] | None = None,
    limit: int = MAX_COMMITMENT_STATE_DATA_CHARS,
) -> str:
    """Render full C-09 block (header + whole items) strictly ``<= MAX_COMMITMENT_STATE_CHARS``."""
    if state is None:
        return ""
    data = render_commitment_state_data(state, standing_promises=standing_promises, limit=limit)
    if not data:
        return ""
    return f"{COMMITMENT_STATE_HEADER}\n\n{data}"


__all__ = [
    "COMMITMENT_STATE_HEADER",
    "CommitmentItemCreate",
    "CommitmentItemPatch",
    "CommitmentSource",
    "CommitmentStateSnapshot",
    "CommitmentStateUpdate",
    "MAX_AGREEMENT_ITEMS",
    "MAX_AGREEMENT_ITEM_LEN",
    "MAX_COMMITMENT_STATE_CHARS",
    "MAX_COMMITMENT_STATE_DATA_CHARS",
    "MAX_STATUS_NOTE_LEN",
    "dedupe_agreements_against_promises",
    "empty_commitment_state",
    "normalize_agreements",
    "normalize_status_note",
    "project_commitment_state",
    "render_commitment_state_block",
    "render_commitment_state_data",
]
