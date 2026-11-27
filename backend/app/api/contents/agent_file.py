"""T2 服务间端点：文件卡片 / Markdown 导出 / C1 关联（2026-11-27）

全部挂 contents 共享 router，鉴权走 `agent_service_user`
（X-Agent-Token + X-On-Behalf-Of，fail-closed；token 未配 503 / 错 token 401），
`include_in_schema=False` —— 这三个端点能以任意用户身份行事，不进公开 OpenAPI。

分工：DB 查询与签票在本模块；字段投影 / 三态 / 输入校验在纯模块
`app.services.file_cards`（裸单测可直接验证）。签票失败一律 unavailable，
不给空 URL、不编造；Office 无派生预览件时降级"仅下载"。
"""
from __future__ import annotations

import uuid
from datetime import UTC, datetime

from fastapi import Depends, Query
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.api.contents.serializers import router
from app.api.deps import agent_service_user
from app.core.errors import ERR_AUTH_001, ERR_CONTENT_005, ERR_CONTENT_010, ERR_FILE_001, ApiError
from app.db.models import CollectionMemoryLink, Content, KnowledgeCollection, MemoryEntry, User
from app.db.session import get_db
from app.infra.query_helpers import alive_clause
from app.schemas.agent_file import (
    AgentFileResult,
    CollectionDeleteOut,
    CollectionLinkIn,
    CollectionLinkOut,
    CollectionWriteIn,
    CollectionWriteOut,
    MarkdownExportIn,
    MarkdownExportOut,
)
from app.schemas.common import ApiResponse
from app.services.external.storage import best_effort_delete, get_storage_backend
from app.services.file_cards import (
    DOWNLOAD_TTL,
    RESULT_NOT_FOUND,
    RESULT_OK,
    RESULT_REJECTED,
    RESULT_UNAVAILABLE,
    build_card,
    export_object_key,
    is_active_memory,
    normalize_collection_payload,
    result,
    validate_link_input,
    validate_markdown,
)


def _row_projection(row: Content) -> dict:
    """ORM → 纯 dict（卡片投影不依赖 sqlalchemy 类型）。"""
    return {
        "id": str(row.id),
        "file_name": row.file_name,
        "content_type": row.content_type,
        "file_kind": row.file_kind,
        "mime": row.mime,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "size_bytes": row.size_bytes,
        "cos_key": row.cos_key,
        "thumbnail_key": row.thumbnail_key,
        "extra": row.extra or {},
    }


def _signer(user_id: str):
    """现签现发（不落库）；后端存储故障抛错由 build_card 转 unavailable。"""

    def sign(key: str, ttl: int) -> str | None:
        return get_storage_backend().get_download_url(key, user_id=user_id, ttl=ttl)

    return sign


@router.get("/agent/file", response_model=ApiResponse[AgentFileResult], include_in_schema=False)
def agent_find_file(
    q: str = Query("", max_length=200, description="按文件名/正文/备注匹配"),
    content_id: str | None = Query(None, max_length=64, description="按 id 精确取回（别人的 → rejected）"),
    content_type: str | None = Query(None, max_length=32, description="按 file_kind 或 content_type 过滤"),
    limit: int = Query(10, ge=1, le=50),
    db: Session = Depends(get_db),
    user: User = Depends(agent_service_user),
):
    """找回原件：只回卡片元数据，不把文件正文/字节读进模型上下文。"""
    sign = _signer(str(user.id))
    if content_id:
        try:
            uuid.UUID(content_id)
        except (ValueError, TypeError):
            return ApiResponse(data=result(RESULT_NOT_FOUND, reason="文件不存在").as_dict())
        target = db.get(Content, content_id)
        if target is None or target.deleted_at is not None:
            return ApiResponse(data=result(RESULT_NOT_FOUND, reason="文件不存在或已删除").as_dict())
        if str(target.user_id) != str(user.id):
            return ApiResponse(data=result(RESULT_REJECTED, reason="文件不属于当前用户").as_dict())
        rows = [target]
    else:
        stmt = select(Content).where(
            Content.user_id == str(user.id), alive_clause(Content)
        )
        if content_type:
            stmt = stmt.where(
                or_(Content.file_kind == content_type, Content.content_type == content_type)
            )
        if q:
            pattern = f"%{q}%"
            stmt = stmt.where(
                or_(
                    Content.file_name.ilike(pattern),
                    Content.text.ilike(pattern),
                    Content.remark.ilike(pattern),
                )
            )
        rows = list(
            db.execute(stmt.order_by(Content.created_at.desc()).limit(limit)).scalars().all()
        )

    if not rows:
        return ApiResponse(data=result(RESULT_NOT_FOUND, reason="没有匹配的文件").as_dict())

    cards = []
    for row in rows:
        card, ok = build_card(_row_projection(row), sign_preview=sign, sign_download=sign)
        if not ok:
            # 签票失败：不给空 URL、不返回半张卡片
            return ApiResponse(
                data=result(RESULT_UNAVAILABLE, reason="文件存储暂不可用，请稍后再试").as_dict()
            )
        cards.append(card)
    return ApiResponse(
        data=result(RESULT_OK, items=cards).as_dict()
    )


@router.post("/agent/export", response_model=ApiResponse[MarkdownExportOut], include_in_schema=False)
def agent_export_markdown(
    req: MarkdownExportIn,
    db: Session = Depends(get_db),
    user: User = Depends(agent_service_user),
):
    """C2：收 Markdown 字节 → 对象存储 → 15min 签名 URL（不复活 Coze）。"""
    try:
        markdown = validate_markdown(req.markdown)
    except ValueError as exc:
        raise ApiError(ERR_CONTENT_005, str(exc), http=422) from exc

    key = export_object_key(str(user.id), req.title)
    backend = get_storage_backend()
    backend.put_object(key, markdown.encode("utf-8"))
    try:
        url = backend.get_download_url(key, user_id=str(user.id), ttl=DOWNLOAD_TTL)
    except Exception as exc:  # noqa: BLE001
        best_effort_delete(key, backend)
        raise ApiError(ERR_FILE_001, "导出签名失败，请稍后重试", http=503) from exc
    if not url:
        best_effort_delete(key, backend)
        raise ApiError(ERR_FILE_001, "导出签名失败，请稍后重试", http=503)
    return ApiResponse(data=MarkdownExportOut(url=url, expires_in=DOWNLOAD_TTL, object_key=key))


@router.post(
    "/agent/collection-link",
    response_model=ApiResponse[CollectionLinkOut],
    include_in_schema=False,
)
def agent_link_collection_memory(
    req: CollectionLinkIn,
    db: Session = Depends(get_db),
    user: User = Depends(agent_service_user),
):
    """C1：收藏↔记忆关联；复合主键幂等，只写关联表，不改 related_memory_ids。"""
    try:
        collection_id, memory_id = validate_link_input(req.collection_id, req.memory_id)
    except ValueError as exc:
        raise ApiError(ERR_CONTENT_005, str(exc), http=422) from exc

    collection = db.get(KnowledgeCollection, collection_id)
    if collection is None:
        raise ApiError(ERR_CONTENT_010, "收藏不存在", http=404)
    if str(collection.user_id) != str(user.id):
        raise ApiError(ERR_AUTH_001, "收藏不属于当前用户", http=403)

    memory = db.scalar(
        select(MemoryEntry).where(MemoryEntry.entry_id == memory_id)
    )
    if memory is None:
        raise ApiError(ERR_CONTENT_010, "记忆不存在", http=404)
    if str(memory.user_id) != str(user.id):
        raise ApiError(ERR_AUTH_001, "记忆不属于当前用户", http=403)
    if not is_active_memory(
        {"valid_to": memory.valid_to, "superseded_by": memory.superseded_by}
    ):
        raise ApiError(ERR_CONTENT_005, "记忆已失效或已被替代，不能关联", http=422)

    if db.get(CollectionMemoryLink, (collection_id, memory_id)) is None:
        db.add(CollectionMemoryLink(collection_id=collection_id, memory_id=memory_id))
        db.commit()
    return ApiResponse(
        data=CollectionLinkOut(linked=True, collection_id=collection_id, memory_id=memory_id)
    )


@router.post(
    "/agent/collection", response_model=ApiResponse[CollectionWriteOut], include_in_schema=False
)
def agent_create_collection(
    req: CollectionWriteIn,
    db: Session = Depends(get_db),
    user: User = Depends(agent_service_user),
):
    """B2 收藏写迁 HTTP：授权闸在 backend，user_id 只从服务间身份取。"""
    try:
        payload = normalize_collection_payload(req.model_dump())
    except ValueError as exc:
        raise ApiError(ERR_CONTENT_005, str(exc), http=422) from exc
    row = KnowledgeCollection(
        user_id=str(user.id),
        **payload,
        importance=3,
        created_at=datetime.now(UTC),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return ApiResponse(data=CollectionWriteOut(collection_id=int(row.id), saved=True))


@router.delete(
    "/agent/collection/{collection_id}",
    response_model=ApiResponse[CollectionDeleteOut],
    include_in_schema=False,
)
def agent_delete_collection(
    collection_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(agent_service_user),
):
    """B5 永久删收藏：只删本人；关联行由 FK ON DELETE CASCADE 清理。"""
    row = db.get(KnowledgeCollection, collection_id)
    if row is None:
        return ApiResponse(data=CollectionDeleteOut(collection_id=collection_id, deleted=False))
    if str(row.user_id) != str(user.id):
        raise ApiError(ERR_AUTH_001, "收藏不属于当前用户", http=403)
    db.delete(row)
    db.commit()
    return ApiResponse(data=CollectionDeleteOut(collection_id=collection_id, deleted=True))
