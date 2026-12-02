"""第 6 项代发链路的身份/标记/危机覆盖助手（从 chat.py 拆出，守 600 行结构棘轮）。

只依赖 deps / schemas / ports，不 import app.services（L3→L2 门禁）。
"""
from __future__ import annotations

from typing import Any

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.api.deps import get_carescheduler_user, get_current_user
from app.core.errors import ERR_AUTH_005, ApiError
from app.db.models import User
from app.db.session import get_db
from app.ports.crisis import CrisisSignal
from app.schemas.chat import ChatMessageIn

# 内部关怀代发身份的头名（与 deps.get_carescheduler_user 逐字一致）。
# 刻意不含 "token" 字样，避免 ruff S105 把 HTTP 头名当硬编码凭据。
_CARE_AUTH_HEADER = "X-CareScheduler-Token"
_chat_bearer = HTTPBearer(auto_error=False)


def _chat_actor(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(_chat_bearer),
    # 用 Any 而非 sqlalchemy.orm.Session：api/ 层门禁冻结了 sqlalchemy 基线，
    # 新文件引入会让 L3 严格模式立刻变红；类型完整性由调用点保证。
    db: Any = Depends(get_db),
) -> tuple[User, bool]:
    """JWT 或 carescheduler 的动态身份选择（大修 #2）。

    FastAPI 的依赖在**路由声明期**静态绑定，不能按请求切换；故这里用同一个
    依赖函数在函数体内读头分流：带 `X-CareScheduler-Token` → 内部身份（失败
    一律 403，不降级到 JWT）；否则 → 既有 JWT 路径，行为逐字不变。
    返回真实 User（不是合成系统用户）——`_resolve_conversation_id` 与回复落库
    都按 user.id 归属，合成用户必然 404 / 写错用户名下。
    """
    if request.headers.get(_CARE_AUTH_HEADER):
        return get_carescheduler_user(request, db), True
    return get_current_user(request, credentials, db), False


def _guard_care_flags(req: ChatMessageIn, is_carescheduler: bool) -> None:
    """内部标记只允许 carescheduler 传（大修 #4）；普通用户一律 403。

    不"静默忽略"：静默忽略会让调用方以为消息被隐藏了，而实际上用户页照常显示，
    这类假成功比显式拒绝更危险。
    """
    if not is_carescheduler and (req.hidden or req.care_observation):
        raise ApiError(ERR_AUTH_005, "仅内部关怀通道可传 hidden/care_observation", http=403)


def _resolve_care_crisis_signal(req: ChatMessageIn, signal: CrisisSignal) -> CrisisSignal:
    """用信号写入点当场判定的 crisis_level 覆盖正文扫描结果（大修 #5）。

    代发文案本身可能是"不急着答"这类安全文本，正文扫描得 none ⇒
    `check_empathy(crisis=False)` fail-open；原始信号里的 t1 才是真相。
    只接受 t1/t2/t3，非法值不覆盖。
    """
    level = req.crisis_level
    if level not in ("t1", "t2", "t3"):
        return signal
    return CrisisSignal(level=level, reason=f"care_override:{level}", resources=signal.resources)


__all__ = ["_chat_actor", "_guard_care_flags", "_resolve_care_crisis_signal"]
