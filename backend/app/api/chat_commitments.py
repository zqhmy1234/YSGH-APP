"""C-09 user-operable commitment state endpoints: view and correct mutual agreements & open loops.

Authority boundaries (zero duplication with C-10 / C-11 / C-12):
  - ``chat_commitment_states`` (C-09): user-confirmed mutual agreements and status note; never overwritten
    by automatic chat extraction.
  - ``chat_unfinished_hooks`` (C-10): authoritative ledger for user todos, assistant follow-ups, and
    pending outcomes. User additions/corrections through C-09 write directly to C-10 with
    ``user_edited=True`` so stale automatic turns cannot revert them and C-10/C-09 stay 100% consistent.
  - ``user_context_invariants`` (C-11): standing promises are referenced read-only in the C-09 view and
    deduplicated out of C-09's outbound prompt block.
"""

from __future__ import annotations

from fastapi import Body, Depends, HTTPException, Query

from app.api import make_router
from app.api.chat_dynamic import commitment_state_payload, unfinished_hook_out
from app.api.deps import get_current_user
from app.core.errors import ERR_CHAT_003, ApiError
from app.db.models import User
from app.domain.chat.commitment_state import (
    MAX_COMMITMENT_STATE_CHARS,
    CommitmentSource,
    CommitmentStateUpdate,
    render_commitment_state_block,
)
from app.domain.chat.unfinished_hooks import MAX_UNFINISHED_HOOKS_CHARS, project_unfinished_hooks
from app.infra.commitment_state import get_commitment_state_port
from app.infra.invariants import get_invariants_port
from app.infra.unfinished_hooks import get_unfinished_hook_port
from app.ports.commitment_state import CommitmentStatePort
from app.ports.invariants import InvariantsPort
from app.ports.unfinished_hooks import UnfinishedHookPort
from app.schemas.chat import (
    CommitmentBudgetOut,
    CommitmentItemCreateIn,
    CommitmentItemPatchIn,
    CommitmentStateOut,
    CommitmentStatePatchIn,
    CommitmentStateUpdateIn,
    UnfinishedHookOut,
)
from app.schemas.common import ApiResponse

router = make_router(prefix="/api/v1/chat/commitments", tags=["chat"])


def _build_commitment_state_out(
    uid: str,
    *,
    commitment_port: CommitmentStatePort,
    hook_port: UnfinishedHookPort,
    invariants_port: InvariantsPort,
    include_closed: bool = False,
) -> CommitmentStateOut:
    snap = commitment_port.get(uid)
    all_hooks = hook_port.list_hooks(uid, include_closed=include_closed)
    open_hooks = [h for h in all_hooks if h.status == "open"] if include_closed else all_hooks
    closed_hooks = [h for h in all_hooks if h.status != "open"] if include_closed else []
    inv = invariants_port.snapshot(uid)
    standing_promises = list(inv.promises) if inv is not None else []

    payload = commitment_state_payload(snap, open_hooks, standing_promises=standing_promises)
    rendered_block = render_commitment_state_block(payload, standing_promises=standing_promises)
    projected_hooks = project_unfinished_hooks(open_hooks)

    user_todos = [unfinished_hook_out(h) for h in open_hooks if h.kind == "user_todo"]
    assistant_followups = [unfinished_hook_out(h) for h in open_hooks if h.kind == "assistant_followup"]
    pending_outcomes = [unfinished_hook_out(h) for h in open_hooks if h.kind == "pending_outcome"]

    if snap.source == "user":
        source: CommitmentSource = "user"
    elif open_hooks or standing_promises:
        source = "derived"
    else:
        source = "empty"

    return CommitmentStateOut(
        source=source,
        agreements=list(snap.agreements),
        standing_promises=standing_promises,
        status_note=snap.status_note,
        user_todos=user_todos,
        assistant_followups=assistant_followups,
        pending_outcomes=pending_outcomes,
        closed_items=[unfinished_hook_out(h) for h in closed_hooks],
        version=snap.version,
        updated_at=snap.updated_at.isoformat() if snap.updated_at else None,
        budget=CommitmentBudgetOut(
            commitment_max_chars=MAX_COMMITMENT_STATE_CHARS,
            commitment_rendered_chars=len(rendered_block),
            commitment_injected_agreements=len(payload["agreements"]),
            hooks_max_chars=MAX_UNFINISHED_HOOKS_CHARS,
            hooks_injected_count=len(projected_hooks),
        ),
    )


@router.get("", response_model=ApiResponse[CommitmentStateOut])
def get_commitment_state(
    include_closed: bool = Query(False, description="是否附带已关闭事项列表（已关闭项不会作为未完成注入模型）"),
    user: User = Depends(get_current_user),
    commitment_port: CommitmentStatePort = Depends(get_commitment_state_port),
    hook_port: UnfinishedHookPort = Depends(get_unfinished_hook_port),
    invariants_port: InvariantsPort = Depends(get_invariants_port),
):
    """查看当前用户的约定状态层（双方约过什么 / 谁答应做什么 / 还有什么悬着；新旧账号无记录返回 empty）。"""
    return ApiResponse(
        data=_build_commitment_state_out(
            str(user.id),
            commitment_port=commitment_port,
            hook_port=hook_port,
            invariants_port=invariants_port,
            include_closed=include_closed,
        )
    )


@router.put("", response_model=ApiResponse[CommitmentStateOut])
def put_commitment_state(
    payload: CommitmentStateUpdateIn = Body(...),
    user: User = Depends(get_current_user),
    commitment_port: CommitmentStatePort = Depends(get_commitment_state_port),
    hook_port: UnfinishedHookPort = Depends(get_unfinished_hook_port),
    invariants_port: InvariantsPort = Depends(get_invariants_port),
):
    """整体保存用户确认的双方约定与当前状态说明（显式用户更正，优先级高于旧对话与自动写入）。"""
    uid = str(user.id)
    commitment_port.update(
        uid,
        CommitmentStateUpdate(
            agreements=tuple(payload.agreements),
            status_note=payload.status_note,
        ),
    )
    return ApiResponse(
        data=_build_commitment_state_out(
            uid,
            commitment_port=commitment_port,
            hook_port=hook_port,
            invariants_port=invariants_port,
        )
    )


@router.patch("", response_model=ApiResponse[CommitmentStateOut])
def patch_commitment_state(
    payload: CommitmentStatePatchIn = Body(...),
    user: User = Depends(get_current_user),
    commitment_port: CommitmentStatePort = Depends(get_commitment_state_port),
    hook_port: UnfinishedHookPort = Depends(get_unfinished_hook_port),
    invariants_port: InvariantsPort = Depends(get_invariants_port),
):
    """局部更正用户确认的双方约定或状态说明。"""
    uid = str(user.id)
    fields_set = frozenset(payload.model_fields_set)
    if fields_set:
        commitment_port.update(
            uid,
            CommitmentStateUpdate(
                agreements=tuple(payload.agreements or ()),
                status_note=payload.status_note,
            ),
            fields_set=fields_set,
        )
    return ApiResponse(
        data=_build_commitment_state_out(
            uid,
            commitment_port=commitment_port,
            hook_port=hook_port,
            invariants_port=invariants_port,
        )
    )


@router.post("/items", response_model=ApiResponse[UnfinishedHookOut])
def create_commitment_item(
    payload: CommitmentItemCreateIn = Body(...),
    user: User = Depends(get_current_user),
    hook_port: UnfinishedHookPort = Depends(get_unfinished_hook_port),
):
    """用户主动新增一条待办/跟进/悬决约定（直接写入 C-10 真源并标记用户优先权威）。"""
    try:
        item = hook_port.create_user_hook(
            str(user.id),
            kind=payload.kind,
            summary=payload.summary,
            target=payload.target,
            due_date=payload.due_date,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return ApiResponse(data=unfinished_hook_out(item))


@router.put("/items/{item_id}", response_model=ApiResponse[UnfinishedHookOut])
@router.patch("/items/{item_id}", response_model=ApiResponse[UnfinishedHookOut])
def patch_commitment_item(
    item_id: str,
    payload: CommitmentItemPatchIn = Body(...),
    user: User = Depends(get_current_user),
    hook_port: UnfinishedHookPort = Depends(get_unfinished_hook_port),
):
    """用户更正或关闭本人的一条约定事项（他人或畸形 ID 返回 404；更正后晚到自动写入不得回退）。"""
    try:
        updated = hook_port.update_user_hook(
            str(user.id),
            item_id,
            fields_set=frozenset(payload.model_fields_set),
            kind=payload.kind,
            summary=payload.summary,
            target=payload.target,
            due_date=payload.due_date,
            status=payload.status,
            close_reason=payload.close_reason,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if updated is None:
        raise ApiError(ERR_CHAT_003, "约定事项不存在", http=404)
    return ApiResponse(data=unfinished_hook_out(updated))


__all__ = ["router"]
