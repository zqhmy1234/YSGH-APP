"""Conversation history: one read path, paginated from newest backwards.

Split from ``chat.py`` to keep the route module under the filesize ratchet.
The response order stays chronological; only the query direction is newest-first.
"""

from __future__ import annotations

from typing import Literal

import sqlalchemy as sa
from fastapi import Depends, Query
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from app.api import make_router
from app.api.chat_dynamic import state_pointer_out, unfinished_hook_out, unfinished_hooks_list_out
from app.api.chat_helpers import _assert_owns_conversation
from app.api.deps import get_current_user
from app.core.errors import ERR_CHAT_003, ERR_CHAT_005, ApiError
from app.db.models import ChatMessage, User
from app.db.session import get_db
from app.infra.chat_state import get_chat_state_port
from app.infra.unfinished_hooks import get_unfinished_hook_port
from app.ports.chat_state import ChatStatePort
from app.ports.unfinished_hooks import UnfinishedHookPort
from app.schemas.chat import (
    ChatConversationListOut,
    ChatConversationOut,
    ChatHistoryItemOut,
    ChatHistoryOut,
    ChatStatePointerOut,
    UnfinishedHookCloseIn,
    UnfinishedHookListOut,
    UnfinishedHookOut,
)
from app.schemas.common import ApiResponse
from app.services.pagination import decode_ts_cursor, encode_ts_cursor

router = make_router(prefix="/api/v1/chat", tags=["chat"])
_HISTORY_DEFAULT_LIMIT = 20


@router.get("/state", response_model=ApiResponse[ChatStatePointerOut])
def get_primary_state_pointer(
    user: User = Depends(get_current_user),
    chat_state_port: ChatStatePort = Depends(get_chat_state_port),
):
    """取当前用户主会话的状态指针（C-12；新账号/旧账号缺状态返回 source=empty，不编造默认值）。"""
    return ApiResponse(data=state_pointer_out(chat_state_port.get_primary(str(user.id))))


@router.get(
    "/conversations/{conversation_id}/state",
    response_model=ApiResponse[ChatStatePointerOut],
)
def get_conversation_state_pointer(
    conversation_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    chat_state_port: ChatStatePort = Depends(get_chat_state_port),
):
    """取指定会话的状态指针（C-12；归属校验同历史读取，他人/畸形会话 ID 返回 404）。"""
    normalized = _assert_owns_conversation(db, str(user.id), conversation_id)
    return ApiResponse(data=state_pointer_out(chat_state_port.get(str(user.id), normalized)))


@router.get("/hooks", response_model=ApiResponse[UnfinishedHookListOut])
def list_unfinished_hooks(
    status: Literal["open", "all"] = Query("open", description="open=仅未闭环钩子；all=含已关闭记录"),
    user: User = Depends(get_current_user),
    hook_port: UnfinishedHookPort = Depends(get_unfinished_hook_port),
):
    """查看当前用户的未完成钩子账（C-10；新账号/旧账号无记录时诚实返回 source=empty）。"""
    uid = str(user.id)
    include_closed = status == "all"
    items = hook_port.list_hooks(uid, include_closed=include_closed)
    open_items = [h for h in items if h.status == "open"] if include_closed else items
    return ApiResponse(data=unfinished_hooks_list_out(items, open_items=open_items))


@router.post("/hooks/{hook_id}/close", response_model=ApiResponse[UnfinishedHookOut])
def close_unfinished_hook(
    hook_id: str,
    req: UnfinishedHookCloseIn,
    user: User = Depends(get_current_user),
    hook_port: UnfinishedHookPort = Depends(get_unfinished_hook_port),
):
    """手动关闭本人的一条未完成钩子（完成/取消后立即撤出后续模型注入；他人/畸形 ID 返回 404）。"""
    closed = hook_port.close_hook(str(user.id), hook_id, status=req.status, reason=req.reason)
    if closed is None:
        raise ApiError(ERR_CHAT_003, "未完成事项不存在", http=404)
    return ApiResponse(data=unfinished_hook_out(closed))


@router.get("/conversations", response_model=ApiResponse[ChatConversationListOut])
def list_conversations(
    limit: int = Query(20, ge=1, le=100, description="最多返回多少个会话（按最后活动倒序）"),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    chat_state_port: ChatStatePort = Depends(get_chat_state_port),
):
    """列出我的会话（按最后一条消息倒序）。

    为什么需要它（2026-12-01）
    --------------------------
    在此之前只有 `GET /conversations/{id}/messages`，必须先知道 id；
    而 `POST /messages` 缺省会新建会话。两者合起来意味着：**只要客户端没把 id 存住，
    昨天的会话就永远找不回来**——数据还在库里，但没有任何入口能再次进入它。
    用户看到的是"第二天打开，它不记得昨天"。

    现在两头都补上：缺省续接最近会话（`_resolve_conversation_id`），
    外加这个列表接口，客户端可以自己选"接着哪段说"。

    预览取**该会话第一条用户消息**：会话的"标题感"来自它是怎么开始的，
    取最后一条会变成"我马上要回你什么"，不是会话的名字。
    """
    uid = str(user.id)
    last_at = func.max(ChatMessage.created_at).label("last_at")
    rows = db.execute(
        select(ChatMessage.conversation_id, last_at, func.count().label("n"))
        .where(ChatMessage.user_id == uid, ChatMessage.hidden.is_(False))
        .group_by(ChatMessage.conversation_id)
        .order_by(last_at.desc())
        .limit(limit)
    ).all()

    out: list[ChatConversationOut] = []
    for conv_id, when, count in rows:
        preview = db.execute(
            select(ChatMessage.content)
            .where(
                ChatMessage.user_id == uid,
                ChatMessage.conversation_id == conv_id,
                ChatMessage.role == "user",
                ChatMessage.hidden.is_(False),
            )
            .order_by(ChatMessage.created_at.asc(), ChatMessage.id.asc())
            .limit(1)
        ).scalar_one_or_none()
        out.append(
            ChatConversationOut(
                conversation_id=str(conv_id),
                last_message_at=when,
                message_count=int(count),
                preview=(preview or "")[:40],
                state_pointer=state_pointer_out(chat_state_port.get(uid, str(conv_id))),
            )
        )
    return ApiResponse(data=ChatConversationListOut(conversations=out))


@router.get("/conversations/{conversation_id}/messages", response_model=ApiResponse[ChatHistoryOut])
def get_history(
    conversation_id: str,
    limit: int | None = Query(
        None,
        ge=1,
        le=200,
        description="每页条数（1-200，返回**最近** N 条）。省略且不带 cursor = 全量（向后兼容）",
    ),
    cursor: str | None = Query(
        None,
        description="取更早一页的游标（取上次响应 data.cursor 原样回传，勿自行拼装）",
    ),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    chat_state_port: ChatStatePort = Depends(get_chat_state_port),
):
    """取本会话历史（时间正序）——客户端进入会话时回填，供“问 AI 带上下文”。

    ## 2026-10-30（P2 D-11）分页：为什么“从最近往回翻”

    改造前无条件取全会话（`order_by(created_at.asc())` 无 limit）。会话越长，进入对话页
    的等待越久；而用户进入时真正要看的是**最后几轮**，几十轮前的历史在首屏之外。
    故分页语义定为「先给最近 limit 条，再按 cursor 往前翻」：
      · SQL 侧 `created_at DESC, id DESC` 取 limit+1（多取一条判 has_more）；
      · **出参仍按时间正序**（客户端渲染顺序不变，改造前的逐条顺序不被打乱）；
      · cursor = 本页**最早**那条，语义是“比它更早”。
    不传 limit/cursor 时全量（老客户端与既有测试的行为原样保留）。
    游标非法 → 422 CHAT_005（不静默退化成第一页：那会让用户以为翻到了更早的消息）。
    """
    normalized = _assert_owns_conversation(db, str(user.id), conversation_id)
    paged = limit is not None or cursor is not None
    # 第 6 项（大修 #8）：系统代发消息 hidden=true 只进 agent 上下文（checkpointer），
    # 不进用户可见历史。用 `sa.false()` 而非 `from sqlalchemy import false`：
    # 后者会让 test_import_boundary 的 BASELINE 精确集合多出 sqlalchemy.false 而变红，
    # 而 `sqlalchemy` 本身已登记，复用同一依赖零新增越界。
    stmt = select(ChatMessage).where(
        ChatMessage.user_id == str(user.id),
        ChatMessage.conversation_id == normalized,
        ChatMessage.hidden == sa.false(),
    )
    if cursor:
        try:
            cursor_ts, cursor_id = decode_ts_cursor(cursor)
        except ValueError as exc:
            raise ApiError(ERR_CHAT_005, f"游标格式无效：{exc}", http=422) from exc
        if cursor_ts is None:
            raise ApiError(ERR_CHAT_005, "游标格式无效：时间位不可为空", http=422)
        stmt = stmt.where(
            or_(
                ChatMessage.created_at < cursor_ts,
                and_(ChatMessage.created_at == cursor_ts, ChatMessage.id < cursor_id),
            )
        )

    if paged:
        effective_limit = limit if limit is not None else _HISTORY_DEFAULT_LIMIT
        rows_desc = db.execute(
            stmt.order_by(ChatMessage.created_at.desc(), ChatMessage.id.desc()).limit(
                effective_limit + 1
            )
        ).scalars().all()
        has_more = len(rows_desc) > effective_limit
        rows = list(reversed(rows_desc[:effective_limit]))
        next_cursor = (
            encode_ts_cursor(rows[0].created_at, str(rows[0].id)) if (has_more and rows) else None
        )
    else:
        effective_limit = None
        rows = db.execute(stmt.order_by(ChatMessage.created_at.asc())).scalars().all()
        has_more = False
        next_cursor = None

    return ApiResponse(
        data=ChatHistoryOut(
            conversation_id=normalized,
            messages=[
                ChatHistoryItemOut(
                    id=str(r.id),
                    role=r.role,
                    kind=r.kind,
                    text=r.content,
                    created_at=r.created_at.isoformat(),
                    chips=list((r.payload or {}).get("chips") or []),
                    cards=list((r.payload or {}).get("cards") or []),
                )
                for r in rows
            ],
            cursor=next_cursor,
            limit=effective_limit,
            has_more=has_more,
            state_pointer=state_pointer_out(chat_state_port.get(str(user.id), normalized)),
        )
    )


__all__ = ["router"]
