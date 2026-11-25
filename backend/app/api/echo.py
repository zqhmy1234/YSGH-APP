"""回响 API（P2-ECHO · 去年今日 + B4 合并八闸）

GET  /api/v1/echo/compare      —— 同场景跨年两张照片对比（用户主动点，不占回响名额）
GET  /api/v1/echo/today        —— 去年今日回响（八闸判定，敏感排除）
GET  /api/v1/echo/preference   —— 用户设置（授权/静默/每日上限）
PUT  /api/v1/echo/preference   —— 写入用户设置（用户隔离，字段白名单）
POST /api/v1/echo/{content_id}/dismiss —— 划掉不再出现
"""
from fastapi import Depends
from sqlalchemy.orm import Session

from app.api import make_router
from app.api.deps import get_current_user, load_alive_content
from app.api.rules.echo import get_today_echo
from app.core.errors import ERR_ECHO_001, ApiError
from app.db.models import User
from app.db.session import get_db
from app.infra.echo_port import get_echo_port
from app.ports.echo import EchoPort
from app.schemas.common import ApiResponse
from app.schemas.echo import (
    EchoCompareOut,
    EchoDismissOut,
    EchoPreferenceIn,
    EchoPreferenceOut,
    EchoTodayOut,
)

router = make_router(prefix="/api/v1/echo", tags=["echo"])


@router.get("/preference", response_model=ApiResponse[EchoPreferenceOut])
def echo_preference_get(
    port: EchoPort = Depends(get_echo_port),
    user: User = Depends(get_current_user),
):
    """读回响设置（缺行时返回建表默认，不写库）。"""
    return ApiResponse(data=EchoPreferenceOut(**port.get_preference(str(user.id))))


@router.put("/preference", response_model=ApiResponse[EchoPreferenceOut])
def echo_preference_put(
    payload: EchoPreferenceIn,
    port: EchoPort = Depends(get_echo_port),
    user: User = Depends(get_current_user),
):
    """写回响设置：字段白名单（enabled/quiet_start/quiet_end/max_per_day），用户隔离。

    channels 与 role_visibility 不接受写入：前者服务端白名单，后者 B8 家庭域预留。
    """
    uid = str(user.id)

    def _reject(message: str):
        # 统一错误信封（ApiError → api_error_handler → {code,message,request_id,details}）
        raise ApiError(ERR_ECHO_001, message, http=422)

    # 显式 null 视为 422（HTTP 层语义：区分"未提供"与"显式关掉"）
    null_fields = [k for k in payload.model_fields_set if getattr(payload, k) is None]
    if null_fields:
        _reject(f"字段不可为 null：{', '.join(null_fields)}")
    data = payload.model_dump(exclude_unset=True)
    # 字段白名单 / HH:MM 合法性是域校验，已下沉到 port（独立入口也挡）；L3 只转 422
    try:
        updated = port.set_preference(uid, data)
    except ValueError as exc:
        _reject(str(exc))
    return ApiResponse(data=EchoPreferenceOut(**updated))


@router.get("/compare", response_model=ApiResponse[EchoCompareOut | None])
def echo_compare(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """同场景跨年对比（第 14 项 A）：复用去年今日八闸候选 + 今年 ±3 天照片。

    不写 EchoHistory、不消耗当天回响名额；无配对返回 data=null，端侧不显示入口。
    """
    return ApiResponse(data=get_echo_port(db).compare_cross_year(str(user.id)))


@router.get("/today", response_model=ApiResponse[EchoTodayOut])
def echo_today(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    result = get_today_echo(db, str(user.id))
    return ApiResponse(data=result)


@router.post("/{content_id}/dismiss", response_model=ApiResponse[EchoDismissOut])
def echo_dismiss(
    content_id: str,
    port: EchoPort = Depends(get_echo_port),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """划掉不再出现（幂等承诺由 EchoPort 适配器保证，见 DbEchoAdapter.dismiss）

    content_id 必须是当前用户未删除的内容（IDOR 防护：非本人/已删 → 404）。
    """
    load_alive_content(db, str(user.id), content_id)  # 归属 + 存在性，非本人 404
    port.dismiss(str(user.id), content_id)
    return ApiResponse(data={"dismissed": True, "content_id": content_id})
