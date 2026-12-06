"""Chat dynamic prompt payload builders (2026-11-28).

Why a separate module: ``chat.py`` is already at the filesize ratchet, and these
two builders are pure projections. They contain no route state and no LLM logic.

Privacy boundaries:
  · environment only carries date/timezone (facts), never user id / device id;
  · memory snapshot only carries the agent-facing narrative text + valid_from,
    never entry_id / user_id / vaulted asset ids.
"""
from __future__ import annotations

import logging
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import text

from app.api.chat_helpers import (
    _kind_for,
    _persona_payload,
    _persona_with_digest,
    _recent_history_seed,
    _reply_payload,
)
from app.core import timeutil
from app.core.timeutil import app_local_tz_name, local_now
from app.db.models import ChatMessage
from app.domain.chat.commitment_state import (
    CommitmentStateSnapshot,
    dedupe_agreements_against_promises,
    project_commitment_state,
)
from app.domain.chat.state_pointer import (
    ChatStatePointerSnapshot,
    StatePointerTurnInput,
    project_state_pointer_fields,
)
from app.domain.chat.unfinished_hooks import (
    HookTurnInput,
    UnfinishedHookItem,
    project_unfinished_hooks,
)
from app.domain.human import build_response_brief
from app.domain.persona.invariants import InvariantsSnapshot
from app.infra.commitment_state import DbCommitmentStateAdapter
from app.infra.unfinished_hooks import DbUnfinishedHookAdapter
from app.ports.chat_state import ChatStatePort
from app.ports.commitment_state import CommitmentStatePort
from app.ports.invariants import InvariantsPort
from app.ports.memory import MemoryPort, MemorySnapshot
from app.ports.persona import PersonaPort
from app.ports.unfinished_hooks import UnfinishedHookPort
from app.schemas.chat import ChatStatePointerOut, UnfinishedHookListOut, UnfinishedHookOut

_ORIG_LOCAL_NOW = local_now

logger = logging.getLogger("yishu.api.chat_dynamic")

MAX_RECENT_MEMORIES = 5
MAX_MEMORY_TEXT_CHARS = 200


def _current_local_now() -> datetime:
    """Resolve current local datetime, honoring monkeypatching on timeutil or chat_dynamic."""
    raw = local_now() if local_now is not _ORIG_LOCAL_NOW else timeutil.local_now()
    tz = timeutil.app_local_tz()
    return raw.replace(tzinfo=tz) if raw.tzinfo is None else raw.astimezone(tz)


def environment_payload() -> dict[str, Any]:
    """本轮环境事实：应用本地日期 + 时区（不猜平台/能力）。"""
    now = _current_local_now()
    return {
        "local_date": now.date().isoformat(),
        "timezone": app_local_tz_name(),
    }


def memory_snapshot_payload(snapshot: MemorySnapshot | None) -> dict[str, Any] | None:
    """把 canonical MemorySnapshot 投影成 prompt 可见的最小形状。

    ``status`` / ``note`` 原样保留（三态与 read model 同源）；``recent`` 只取
    narrative 最近 5 条，按 valid_from + 原句。digest 不在这里重复注入——它
    已由 persona.profile_digest 走 consent gate 单独注入。
    """
    if snapshot is None:
        return None
    recent: list[dict[str, str]] = []
    for episode in snapshot.narrative[:MAX_RECENT_MEMORIES]:
        text = str(episode.text or "").strip()
        if not text:
            continue
        recent.append(
            {
                "text": text[:MAX_MEMORY_TEXT_CHARS],
                "valid_from": str(episode.valid_from or "").strip()[:32],
            }
        )
    return {
        "status": str(snapshot.status),
        "note": str(snapshot.note or "").strip()[:64],
        "recent": recent,
    }


def invariants_payload(snapshot: InvariantsSnapshot | None) -> dict[str, Any]:
    """Project C-11 invariants into prompt-visible shape (no user_id / version / internal meta)."""
    if snapshot is None:
        return {
            "address_user": None,
            "address_people": [],
            "promises": [],
            "taboos": [],
            "relationship_years": None,
        }
    return {
        "address_user": snapshot.address_user,
        "address_people": [
            {"name": item.name, "call_as": item.call_as}
            for item in snapshot.address_people
        ],
        "promises": list(snapshot.promises),
        "taboos": list(snapshot.taboos),
        "relationship_years": snapshot.relationship_years,
    }


def invariants_payload_safe(port: InvariantsPort, user_id: str) -> dict[str, Any]:
    """Read user-scoped invariants for chat; errors degrade to empty fields without fabricating values."""
    try:
        return invariants_payload(port.snapshot(user_id))
    except Exception:  # noqa: BLE001 —— 读取异常不阻断对话、不编造默认值
        logger.exception("不变量表读取失败 user=%s", user_id)
        return invariants_payload(None)


def state_pointer_payload(snapshot: ChatStatePointerSnapshot | None) -> dict[str, Any]:
    """Project C-12 state pointer into model-visible shape (no user_id / conversation_id / internal meta)."""
    if snapshot is None or snapshot.source == "empty":
        return {
            "current_topic": None,
            "emotional_tone": None,
            "unanswered_items": [],
        }
    topic, tone, items = project_state_pointer_fields(
        snapshot.current_topic,
        snapshot.emotional_tone,
        snapshot.unanswered_items,
    )
    return {
        "current_topic": topic,
        "emotional_tone": tone,
        "unanswered_items": list(items),
    }


def state_pointer_out(snapshot: ChatStatePointerSnapshot) -> ChatStatePointerOut:
    """Convert domain snapshot to public API response DTO using the same whole-item budget projection."""
    topic, tone, items = project_state_pointer_fields(
        snapshot.current_topic,
        snapshot.emotional_tone,
        snapshot.unanswered_items,
    )
    return ChatStatePointerOut(
        conversation_id=snapshot.conversation_id,
        current_topic=topic,
        emotional_tone=tone,
        unanswered_items=list(items),
        source=snapshot.source,
        version=snapshot.version,
        last_turn_seq=snapshot.last_turn_seq,
        last_turn_at=snapshot.last_turn_at.isoformat() if snapshot.last_turn_at else None,
        updated_at=snapshot.updated_at.isoformat() if snapshot.updated_at else None,
    )


def state_pointer_payload_safe(
    port: ChatStatePort,
    user_id: str,
    conversation_id: str,
) -> dict[str, Any]:
    """Read conversation state pointer for chat prompt injection; errors degrade to empty without fabricating."""
    try:
        return state_pointer_payload(port.get(user_id, conversation_id))
    except Exception:  # noqa: BLE001 —— 读取异常不阻断对话、不编造默认值
        logger.exception("状态指针读取失败 user=%s conv=%s", user_id, conversation_id)
        return state_pointer_payload(None)


def allocate_turn_seq_safe(port: ChatStatePort) -> int:
    """Allocate a monotonically increasing turn sequence at request ingress."""
    try:
        return port.next_turn_seq()
    except Exception:  # noqa: BLE001 —— 序列异常时回落 0（record_turn 按入站时间守卫，绝不补领新号）
        logger.exception("状态指针轮次序列分配失败")
        return 0


def allocate_turn_ingress(
    db: Any, port: ChatStatePort, user_id: str, conversation_id: str
) -> tuple[int, datetime | None]:
    """Serialize sequence and clock sampling for this conversation until the user message commits."""
    try:
        with db.begin_nested():
            db.execute(
                text("SELECT pg_advisory_xact_lock(hashtext('chat_state_ingress'), hashtext(:scope))"),
                {"scope": f"{user_id}:{conversation_id}"},
            )
            # The sequence SAVEPOINT can roll back without releasing the ingress lock.
            turn_seq = allocate_turn_seq_safe(port)
            turn_at = db.execute(text("SELECT clock_timestamp()")).scalar_one()
    except Exception:  # noqa: BLE001 —— 缺少可靠的入站时间时保留聊天回复和已有指针
        logger.exception("状态指针入站顺序采样失败")
        return 0, None
    return turn_seq, turn_at


def record_turn_state_safe(
    port: ChatStatePort,
    *,
    user_id: str,
    conversation_id: str,
    user_message_id: str,
    reply_message_id: str,
    user_text: str,
    reply_text: str,
    turn_seq: int,
    turn_at: datetime | None,
    hidden: bool = False,
    care_observation: bool = False,
) -> ChatStatePointerOut | None:
    """Update C-12 state pointer after a valid user-visible turn commits.

    Hidden system messages / care observations never overwrite the user's
    visible conversation state pointer; persistence errors are logged and never
    erase the already-committed chat reply.
    """
    try:
        if hidden or care_observation or turn_at is None:
            return state_pointer_out(port.get(user_id, conversation_id))
        snapshot = port.record_turn(
            user_id,
            conversation_id,
            StatePointerTurnInput(
                user_text=user_text,
                reply_text=reply_text,
                user_message_id=user_message_id,
                reply_message_id=reply_message_id,
                turn_seq=turn_seq,
                turn_at=turn_at,
            ),
        )
        return state_pointer_out(snapshot)
    except Exception:  # noqa: BLE001 —— 状态指针写失败不丢已落库回复
        logger.exception("状态指针更新失败 user=%s conv=%s", user_id, conversation_id)
        return None


def record_chat_reply_state(
    port: ChatStatePort,
    *,
    user_id: str,
    conversation_id: str,
    user_message_id: str,
    user_text: str,
    reply_row: Any,
    turn_seq: int,
    turn_at: datetime | None,
    hidden: bool = False,
    care_observation: bool = False,
) -> ChatStatePointerOut | None:
    """Thin wrapper shared by sync and stream chat endpoints after reply_row commits."""
    return record_turn_state_safe(
        port,
        user_id=user_id,
        conversation_id=conversation_id,
        user_message_id=user_message_id,
        reply_message_id=str(reply_row.id),
        user_text=user_text,
        reply_text=str(reply_row.content or ""),
        turn_seq=turn_seq,
        turn_at=turn_at,
        hidden=hidden,
        care_observation=care_observation,
    )


def unfinished_hook_out(item: UnfinishedHookItem) -> UnfinishedHookOut:
    """Convert domain hook item to public API DTO."""
    return UnfinishedHookOut(
        id=item.id,
        kind=item.kind,
        owner=item.owner,
        status=item.status,
        summary=item.summary,
        target=item.target,
        due_date=item.due_date.isoformat() if item.due_date else None,
        evidence_source=item.evidence_source,
        evidence_text=item.evidence_text,
        mention_count=item.mention_count,
        user_edited=item.user_edited,
        version=item.version,
        close_reason=item.close_reason,
        closed_at=item.closed_at.isoformat() if item.closed_at else None,
        created_at=item.created_at.isoformat() if item.created_at else None,
        updated_at=item.updated_at.isoformat() if item.updated_at else None,
    )


def unfinished_hooks_list_out(
    items: list[UnfinishedHookItem],
    *,
    open_items: list[UnfinishedHookItem] | None = None,
) -> UnfinishedHookListOut:
    """Build public list response with exact whole-item injected count."""
    open_pool = open_items if open_items is not None else [h for h in items if h.status == "open"]
    projected = project_unfinished_hooks(open_pool)
    return UnfinishedHookListOut(
        source="ledger" if items else "empty",
        total_open=len(open_pool),
        injected_count=len(projected),
        items=[unfinished_hook_out(h) for h in items],
    )


def unfinished_hooks_payload(items: list[UnfinishedHookItem] | None) -> dict[str, Any]:
    """Project C-10 open hooks into model-visible shape (whole items <= 300 chars; zero internal IDs)."""
    if not items:
        return {"items": []}
    projected = project_unfinished_hooks(items)
    return {
        "items": [
            {
                "kind": h.kind,
                "owner": h.owner,
                "summary": h.summary,
                "target": h.target,
                "due_date": h.due_date.isoformat() if h.due_date else None,
            }
            for h in projected
        ]
    }


def unfinished_hooks_payload_safe(port: UnfinishedHookPort, user_id: str) -> dict[str, Any]:
    """Read user-scoped open hooks for prompt injection; errors degrade to empty without blocking chat."""
    try:
        return unfinished_hooks_payload(port.list_hooks(user_id, include_closed=False))
    except Exception:  # noqa: BLE001 —— 钩子账读失败不阻断对话、不编造条目
        logger.exception("未完成钩子账读取失败 user=%s", user_id)
        return unfinished_hooks_payload(None)


def commitment_state_payload(
    snapshot: CommitmentStateSnapshot | None,
    open_hooks: list[UnfinishedHookItem] | None,
    *,
    standing_promises: list[str] | tuple[str, ...] = (),
) -> dict[str, Any]:
    """Project C-09 commitment state into model-visible shape (<= 400 chars; zero IDs; zero C-10/C-11 dupes)."""
    open_only = [h for h in (open_hooks or ()) if h.status == "open"]
    user_todo_count = sum(1 for h in open_only if h.kind == "user_todo")
    assistant_followup_count = sum(1 for h in open_only if h.kind == "assistant_followup")
    pending_outcome_count = sum(1 for h in open_only if h.kind == "pending_outcome")
    raw_agreements = snapshot.agreements if snapshot is not None else ()
    unique_agreements = dedupe_agreements_against_promises(raw_agreements, standing_promises)
    fitted_agreements, fitted_note, _ = project_commitment_state(
        unique_agreements,
        snapshot.status_note if snapshot is not None else None,
        user_todo_count=user_todo_count,
        assistant_followup_count=assistant_followup_count,
        pending_outcome_count=pending_outcome_count,
    )
    return {
        "agreements": list(fitted_agreements),
        "status_note": fitted_note,
        "user_todo_count": user_todo_count,
        "assistant_followup_count": assistant_followup_count,
        "pending_outcome_count": pending_outcome_count,
    }


def commitment_state_payload_safe(
    port: CommitmentStatePort,
    user_id: str,
    open_hooks: list[UnfinishedHookItem] | None,
    *,
    standing_promises: list[str] | tuple[str, ...] = (),
) -> dict[str, Any]:
    """Read user-scoped C-09 commitment state for prompt injection; errors degrade cleanly without fabricating."""
    try:
        return commitment_state_payload(
            port.get(user_id),
            open_hooks,
            standing_promises=standing_promises,
        )
    except Exception:  # noqa: BLE001 —— 约定状态读失败不阻断对话、不编造条目
        logger.exception("约定状态层读取失败 user=%s", user_id)
        return commitment_state_payload(None, open_hooks, standing_promises=standing_promises)


def _local_date_from_turn_at(turn_at: datetime | None) -> date | None:
    if turn_at is None:
        return None
    tz = timeutil.app_local_tz()
    aware = turn_at.replace(tzinfo=UTC) if turn_at.tzinfo is None else turn_at
    return aware.astimezone(tz).date()


def record_turn_hooks_safe(
    port: UnfinishedHookPort,
    *,
    user_id: str,
    conversation_id: str,
    user_message_id: str,
    reply_message_id: str,
    user_text: str,
    reply_text: str,
    turn_seq: int = 0,
    turn_at: datetime | None = None,
    reference_date: date | None = None,
    hidden: bool = False,
    care_observation: bool = False,
) -> None:
    """Update C-10 unfinished hooks ledger after a valid user-visible turn commits."""
    if hidden or care_observation:
        return
    try:
        ref_date = reference_date or _local_date_from_turn_at(turn_at) or _current_local_now().date()
        port.apply_turn(
            user_id,
            conversation_id,
            HookTurnInput(
                user_text=user_text,
                reply_text=reply_text,
                reference_date=ref_date,
                user_message_id=user_message_id,
                reply_message_id=reply_message_id,
                turn_seq=turn_seq,
                turn_at=turn_at,
            ),
        )
    except Exception:  # noqa: BLE001 —— 钩子账写失败不丢已落库回复
        logger.exception("未完成钩子账更新失败 user=%s conv=%s", user_id, conversation_id)


def build_turn_context(
    db: Any,
    *,
    user_id: str,
    conversation_id: str,
    message_id: str,
    content: str,
    persona_port: PersonaPort,
    memory_port: MemoryPort,
    invariants_port: InvariantsPort,
    chat_state_port: ChatStatePort,
    unfinished_hook_port: UnfinishedHookPort | None = None,
    commitment_state_port: CommitmentStatePort | None = None,
) -> dict[str, Any]:
    """Assemble shared per-turn agent kwargs for both sync and stream chat paths."""
    persona = _persona_with_digest(db, user_id, _persona_payload(persona_port, user_id))
    invariants = invariants_payload_safe(invariants_port, user_id)
    state_pointer = state_pointer_payload_safe(chat_state_port, user_id, conversation_id)
    hook_port = unfinished_hook_port or DbUnfinishedHookAdapter(db)
    try:
        open_hooks = hook_port.list_hooks(user_id, include_closed=False)
    except Exception:  # noqa: BLE001 —— 钩子账读失败不阻断对话、不编造条目
        logger.exception("未完成钩子账读取失败 user=%s", user_id)
        open_hooks = []
    unfinished_hooks = unfinished_hooks_payload(open_hooks)
    commit_port = commitment_state_port or DbCommitmentStateAdapter(db)
    commitment_state = commitment_state_payload_safe(
        commit_port,
        user_id,
        open_hooks,
        standing_promises=invariants.get("promises") or (),
    )
    response_brief = build_response_brief(content, message_id=message_id).model_dump()
    environment = environment_payload()
    try:
        memory_snapshot = memory_snapshot_payload(memory_port.read(user_id))
    except Exception:  # noqa: BLE001 —— 记忆读失败不能打断对话
        logger.exception("记忆快照读取失败 user=%s conv=%s", user_id, conversation_id)
        memory_snapshot = {"status": "unavailable", "note": "store_unavailable", "recent": []}
    history, history_omitted, history_in_turn_omitted = _recent_history_seed(
        db, user_id, conversation_id, exclude_id=message_id
    )
    turn_ctx: dict[str, Any] = {
        "persona": persona,
        "invariants": invariants,
        "state_pointer": state_pointer,
        "commitment_state": commitment_state,
        "unfinished_hooks": unfinished_hooks,
        "response_brief": response_brief,
        "environment": environment,
        "memory_snapshot": memory_snapshot,
        "history": history,
    }
    if history_omitted > 0:
        turn_ctx["history_omitted"] = history_omitted
    if history_in_turn_omitted > 0:
        turn_ctx["history_in_turn_omitted"] = history_in_turn_omitted
    return turn_ctx


def persist_assistant_reply_with_state(
    db: Any,
    chat_state_port: ChatStatePort,
    *,
    user_id: str,
    conversation_id: str,
    user_message_id: str,
    user_text: str,
    reply_text: str,
    meta: dict | None,
    agent_latency_ms: int | None,
    turn_seq: int,
    turn_at: datetime | None,
    hidden: bool = False,
    care_observation: bool = False,
    unfinished_hook_port: UnfinishedHookPort | None = None,
) -> tuple[ChatMessage, ChatStatePointerOut | None]:
    """Commit assistant ChatMessage and update C-12 state pointer + C-10 unfinished hooks on one shared path."""
    reply_payload = _reply_payload(meta)
    cards = (reply_payload or {}).get("cards") or []
    chips = (reply_payload or {}).get("chips") or []
    reply_row = ChatMessage(
        user_id=user_id,
        conversation_id=conversation_id,
        role="assistant",
        content=reply_text,
        kind=_kind_for(reply_text, cards, chips),
        payload=reply_payload,
        agent_latency_ms=agent_latency_ms,
    )
    db.add(reply_row)
    db.commit()
    db.refresh(reply_row)
    state_out = record_chat_reply_state(
        chat_state_port,
        user_id=user_id,
        conversation_id=conversation_id,
        user_message_id=user_message_id,
        user_text=user_text,
        reply_row=reply_row,
        turn_seq=turn_seq,
        turn_at=turn_at,
        hidden=hidden,
        care_observation=care_observation,
    )
    if turn_at is not None:
        hook_port = unfinished_hook_port or DbUnfinishedHookAdapter(db)
        record_turn_hooks_safe(
            hook_port,
            user_id=user_id,
            conversation_id=conversation_id,
            user_message_id=user_message_id,
            reply_message_id=str(reply_row.id),
            user_text=user_text,
            reply_text=str(reply_row.content or ""),
            turn_seq=turn_seq,
            turn_at=turn_at,
            hidden=hidden,
            care_observation=care_observation,
        )
    return reply_row, state_out


__all__ = [
    "allocate_turn_ingress",
    "allocate_turn_seq_safe",
    "build_turn_context",
    "commitment_state_payload",
    "commitment_state_payload_safe",
    "environment_payload",
    "invariants_payload",
    "invariants_payload_safe",
    "memory_snapshot_payload",
    "persist_assistant_reply_with_state",
    "record_chat_reply_state",
    "record_turn_hooks_safe",
    "record_turn_state_safe",
    "state_pointer_out",
    "state_pointer_payload",
    "state_pointer_payload_safe",
    "unfinished_hook_out",
    "unfinished_hooks_list_out",
    "unfinished_hooks_payload",
    "unfinished_hooks_payload_safe",
]
