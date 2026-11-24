"""B6 信任域 API（用途授权 / 保险箱 / 数据活动审计）

GET  /api/v1/trust/consents          —— 用途授权清单（5 项，含未表态）
PUT  /api/v1/trust/consents          —— 授予或撤回一个用途
GET  /api/v1/trust/vault             —— 我锁了哪些内容
POST /api/v1/trust/vault/lock        —— 锁一条内容
POST /api/v1/trust/vault/unlock      —— 解锁（验服务端令牌）
GET  /api/v1/trust/vault/{content_id}/token —— 取解锁令牌（本人当场）
GET  /api/v1/trust/audit             —— 我的数据活动记录
"""
from __future__ import annotations

from fastapi import Depends, Query
from sqlalchemy.orm import Session

from app.api import make_router
from app.api.deps import get_current_user
from app.core.errors import ERR_ECHO_001, ApiError
from app.db.session import get_db
from app.infra.consent import get_consent_port
from app.infra.vault import get_vault_port
from app.ports.ports_extra import ConsentPort, VaultPort
from app.schemas.common import ApiResponse
from app.schemas.trust import (
    AuditListOut,
    ConsentListOut,
    ConsentSetIn,
    VaultItemOut,
    VaultLockIn,
    VaultTokenOut,
    VaultUnlockIn,
)
from app.services.audit import list_audit

router = make_router(prefix="/api/v1/trust", tags=["trust"])


def _iso(dt):
    return dt.isoformat() if dt else None


@router.get("/consents", response_model=ApiResponse[ConsentListOut])
def consents_get(
    port: ConsentPort = Depends(get_consent_port),
    user=Depends(get_current_user),
):
    items = port.list(str(user.id))
    return ApiResponse(data=ConsentListOut(
        items=[{
            "scope": i.scope, "label": i.label, "state": i.state,
            "granted": i.granted, "updated_at": _iso(i.updated_at),
        } for i in items]
    ))


@router.put("/consents", response_model=ApiResponse[dict])
def consents_put(
    payload: ConsentSetIn,
    port: ConsentPort = Depends(get_consent_port),
    user=Depends(get_current_user),
):
    try:
        view = port.set(str(user.id), payload.scope, payload.granted)
    except ValueError as exc:
        raise ApiError(ERR_ECHO_001, str(exc), http=422) from exc
    # L2 port 返回三态结构化视图；L3 转成既有 API shape（state 用 DB 词以兼容前端）
    return ApiResponse(data={
        "scope": view.scope,
        "label": view.label,
        "state": "granted" if view.granted else "revoked",
        "granted": view.granted,
        "updated_at": _iso(view.updated_at),
    })


@router.get("/vault", response_model=ApiResponse[list[VaultItemOut]])
def vault_list(
    port: VaultPort = Depends(get_vault_port),
    user=Depends(get_current_user),
):
    return ApiResponse(data=[
        {
            "content_id": i.content_id, "note": i.note,
            "created_at": i.created_at, "granted_roles": list(i.granted_roles),
        }
        for i in port.list(str(user.id))
    ])


@router.post("/vault/lock", response_model=ApiResponse[dict])
def vault_lock(
    payload: VaultLockIn,
    port: VaultPort = Depends(get_vault_port),
    user=Depends(get_current_user),
):
    # 内容归属/存在性错误由 port 抛 ApiError（CONTENT_010），原样透传
    return ApiResponse(data=port.lock(
        str(user.id), payload.content_id, note=payload.note
    ))


@router.post("/vault/unlock", response_model=ApiResponse[dict])
def vault_unlock(
    payload: VaultUnlockIn,
    port: VaultPort = Depends(get_vault_port),
    user=Depends(get_current_user),
):
    result = port.unlock(str(user.id), payload.content_id, payload.key)
    if result != "ok":
        raise ApiError(ERR_ECHO_001, "解锁失败：令牌错误或内容未锁定", http=400)
    return ApiResponse(data={"ok": True, "reason": "ok"})


@router.get("/vault/{content_id}/token", response_model=ApiResponse[VaultTokenOut])
def vault_token(
    content_id: str,
    port: VaultPort = Depends(get_vault_port),
    user=Depends(get_current_user),
):
    return ApiResponse(data=VaultTokenOut(
        content_id=content_id, key=port.token(str(user.id), content_id)
    ))


@router.get("/audit", response_model=ApiResponse[AuditListOut])
def audit_list(
    limit: int = Query(50, ge=1, le=200),
    action: str | None = None,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    try:
        items = list_audit(db, str(user.id), limit=limit, action=action)
    except ValueError as exc:
        raise ApiError(ERR_ECHO_001, str(exc), http=422) from exc
    return ApiResponse(data=AuditListOut(
        items=[{**i, "created_at": _iso(i["created_at"])} for i in items]
    ))
