"""人际关系读写两工具（第25项 T04）：英文工具名 + 中文参数值。

设计约束（定稿 §六 / 增量架构 §3-§4）：
  * 只经 ``clients.backend_client`` 的 HTTP 契约；agent 侧不读库、不推导派生字段。
  * 写前由 sp 口头复述确认；工具没有 ``confirmed`` 入参、无二阶段协议。
  * ``epistemic`` 不入参，后端恒 ``user_confirmed``；``idempotency_key`` 由工具生成。
  * 403 / 422 由工具降级成诚实的 rejected 结果，不伪装成成功或空数据。

取值域常量与 T01 ``app/ports/person_relations.py`` 逐项对齐。agent 侧没有 backend
的 sys.path，故在此放一份扁平镜像；``tests/agentv3/test_person_tools.py`` 锁定其值，
backend 侧 ``test_shared_contract_parity.py`` 锁定 wire 字段集，两侧同时漂移会被抓到。
"""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import UTC, datetime
from typing import Any

from langchain.tools import tool

from clients.backend_client import BackendError, get_backend_client

logger = logging.getLogger(__name__)

# ── T01 ports 取值域镜像（中文标签值；英文默认码仅两个内部值）────────────────
ORIGINS: tuple[str, ...] = (
    "血缘", "姻亲", "地缘", "业缘", "学缘", "趣缘", "拟制", "制度服务", "数字算法", "其他未知",
)
ORIGIN_DEFAULT = "other_unknown"
SIDES: tuple[str, ...] = ("直系", "内", "外", "配偶方", "拟制内", "不适用")
SIDE_DEFAULT = "na"
EXCHANGE_AXES: tuple[str, ...] = ("instrumental", "affective", "obligation", "actual")
PHASE_EVENTS: tuple[str, ...] = ("亲近↑", "疏远↓", "断交", "回暖", "重新联系", "冲突", "和解")
RETURN_HOMOGENEITY: tuple[str, ...] = ("同质", "混合", "异质")
RETURN_TIMING: tuple[str, ...] = ("即时", "延后", "长期")
ORIENTATIONS: tuple[str, ...] = (
    "顾人|顾己", "真情|功利", "自愿|被动", "谦让|争取", "救助|冷漠", "热情|冷淡",
)
MAX_TYPE_LABEL = 10
MAX_ORIENTATIONS = 6
MAX_PHASE_EVENTS = 50
MAX_NOTE_CHARS = 200
UNEVALUATED = "未评估"

UNAUTHORIZED_HINT = "未授权，去设置开启 personalization"
INVALID_HINT = "参数不合法"


def _idempotency_key(display_name: str, supplied: str = "") -> str:
    """工具内部生成 ≥8 位幂等键：display_name + 时间戳哈希；显式实参优先（重试用）。"""
    key = (supplied or "").strip()
    if key:
        return key[:64]
    raw = f"{display_name.strip()}|{datetime.now(UTC).isoformat()}".encode()
    return "p_" + hashlib.sha256(raw).hexdigest()[:16]


def _unauthorized(exc: BackendError) -> bool:
    """403 由 status_code 判定，不靠文案匹配（归一化异常只带 kind/status_code）。"""
    return int(getattr(exc, "status_code", 0) or 0) == 403


def _rejected(reason: str, status: str = "rejected") -> str:
    return json.dumps(
        {"status": status, "person_id": "", "effective_state": UNEVALUATED, "reason": reason},
        ensure_ascii=False,
    )


@tool
def list_persons(limit: int = 50) -> str:
    """列出当前用户已确认的人物关系（只读，未授权时返回空列表与提示）。

    Args:
        limit: 返回条数上限，1~100，默认50

    Returns:
        JSON 字符串：items 为人物数组（含 origin/closeness/side/effective_state 等六维），
        suppressed 为空串表示正常；未授权或后端不可用时 items 为空并给出提示。
    """
    try:
        count = max(1, min(int(limit), 100))
    except (TypeError, ValueError):
        count = 50
    try:
        response = get_backend_client().list_persons(limit=count)
    except BackendError as exc:
        reason = UNAUTHORIZED_HINT if _unauthorized(exc) else f"人物服务暂不可用（{exc.kind}）"
        logger.warning("person list degraded: %s", exc.kind)
        return json.dumps({"items": [], "suppressed": reason}, ensure_ascii=False)
    items = response.data if isinstance(response.data, list) else []
    return json.dumps({"items": items, "suppressed": ""}, ensure_ascii=False)


@tool
def record_person(
    display_name: str,
    kin_term: str | None = None,
    origin: str = ORIGIN_DEFAULT,
    type_label: list[str] | None = None,
    closeness: int | None = None,
    closeness_overridden: bool = False,
    generation_delta: int = 0,
    rank: str | None = None,
    side: str = SIDE_DEFAULT,
    exchange: dict[str, Any] | None = None,
    phase_state: dict[str, Any] | None = None,
    phase_events: list[dict[str, Any]] | None = None,
    valid_from: str | None = None,
    valid_to: str | None = None,
    relation: str = "other",
    idempotency_key: str = "",
) -> str:
    """记录一个用户口头确认的人物关系（六维；不推断未说出的内容）。

    Args:
        display_name: 人物称呼（必填，用户原话）
        kin_term: 中文称呼（如 三舅、老伴），只存用户原话
        origin: 缘起，十选一：血缘/姻亲/地缘/业缘/学缘/趣缘/拟制/制度服务/数字算法/其他未知
        type_label: 具体类型开放标签，最多10条（发小/室友/点赞之交等不进枚举）
        closeness: 实际亲疏整数0~9，越小越近；留空表示未评估
        closeness_overridden: 是否由用户调离弱默认
        generation_delta: 辈分，+n长辈/-n晚辈/0平辈
        rank: 同辈排行原话（伯仲叔季等）
        side: 内外宗支：直系/内/外/配偶方/拟制内/不适用
        exchange: 交往法则四主轴 instrumental/affective/obligation/actual 各0~4
        phase_state: 时态当前态，如 {"state": "已婚"}；合法态由缘起决定
        phase_events: 强度事件数组，类型取 亲近↑/疏远↓/断交/回暖/重新联系/冲突/和解
        valid_from: 整体有效期起（YYYY-MM-DD）
        valid_to: 整体有效期止（YYYY-MM-DD）
        relation: 兼容显示标签，默认 other；不由缘起推导
        idempotency_key: 无需填写，留空时工具按称呼+时间自动生成（≥8位）

    Returns:
        JSON 字符串：status=ok 含 person_id 与服务端 effective_state；
        403 为 reason=未授权，422 为 reason=参数不合法。
    """
    name = (display_name or "").strip()
    if not name:
        return _rejected(INVALID_HINT)
    payload: dict[str, Any] = {
        "display_name": name,
        "idempotency_key": _idempotency_key(name, idempotency_key),
        "relation": relation or "other",
        "kin_term": kin_term,
        "origin": origin or ORIGIN_DEFAULT,
        "type_label": list(type_label or []),
        "closeness": closeness,
        "closeness_overridden": bool(closeness_overridden),
        "generation_delta": generation_delta,
        "rank": rank,
        "side": side or SIDE_DEFAULT,
        "exchange": exchange,
        "phase_state": phase_state,
        "phase_events": list(phase_events or []),
        "valid_from": valid_from,
        "valid_to": valid_to,
    }
    try:
        response = get_backend_client().record_person(payload)
    except BackendError as exc:
        if _unauthorized(exc):
            return _rejected(UNAUTHORIZED_HINT)
        if int(getattr(exc, "status_code", 0) or 0) == 422 or getattr(exc, "kind", "") == "contract":
            return _rejected(INVALID_HINT)
        logger.warning("person record unavailable: %s", exc.kind)
        return _rejected(f"人物服务暂不可用（{exc.kind}）")
    data = response.data if isinstance(response.data, dict) else {}
    return json.dumps(
        {
            "status": "ok",
            "person_id": str(data.get("person_id", "")),
            "effective_state": str(data.get("effective_state", UNEVALUATED)),
            "reason": "",
        },
        ensure_ascii=False,
    )


__all__ = ["list_persons", "record_person"]
