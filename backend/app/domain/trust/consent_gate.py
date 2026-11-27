"""用途授权统一消费入口（B6 · 功能清单第 16 项 · 2026-11-25 五项全上线）。

背景：CONSENT_SCOPES 五项此前只有 personalization 有消费点，其余四项是
"用户可设置但系统不读"的空开关。本模块提供**单一 gate 入口**，让所有
消费方（含未来的）经同一处判定，并在代码里如实标注每项的接通状态。

设计纪律：
1. 这里不发明业务语义——消费方必须自己调用 gate，gate 不主动拦截任何路径；
2. 未接通的 scope 返回 `enforced=False`，表示"当前无消费方，设置仅作声明"——
   这是诚实状态，不是假实现；
3. personalization 已接通（画像/记忆/人物三处），标记 enforced=True；
4. 接入新消费方时，只需在 SCOPE_STATUS 标 enforced=True 并在消费点调用 gate。
"""

from __future__ import annotations

from dataclasses import dataclass

from app.ports.ports_extra import CONSENT_SCOPES, ConsentPort

# 每项 scope 的接通状态（代码级事实，随实现推进更新）
# enforced=True 表示已有真实消费方调用 gate；False 表示设置可用但尚无消费方。
SCOPE_STATUS: dict[str, bool] = {
    "personalization": True,   # api/memory.py, api/agent_profile.py, domain/persona/service.py
    "model_training": False,   # 预留：SetFit 纠错微调目前无"用户内容训练"消费点
    "family_share": False,     # 预留：依赖 B8 家庭域（当前未实现）
    "support_access": False,   # 预留：客服工单系统未接入
    "research_analysis": False,  # 预留：匿名统计/评测语料未接 gate
}


@dataclass(frozen=True)
class GateDecision:
    scope: str
    granted: bool
    enforced: bool
    reason: str = ""


def evaluate(port: ConsentPort, user_id: str, scope: str) -> GateDecision:
    """统一 gate 判定：返回授权状态 + 是否被系统实际执行。

    消费方用法：
        d = evaluate(port, user_id, "personalization")
        if d.enforced and not d.granted:
            return unavailable_response(...)
    """
    if scope not in CONSENT_SCOPES:
        return GateDecision(scope=scope, granted=False, enforced=False, reason="unknown_scope")
    granted = port.is_granted(user_id, scope)
    enforced = SCOPE_STATUS.get(scope, False)
    reason = "" if (not enforced or granted) else "consent_not_granted"
    return GateDecision(scope=scope, granted=granted, enforced=enforced, reason=reason)


def all_for_user(port: ConsentPort, user_id: str) -> tuple[GateDecision, ...]:
    """一次取全部五项的判定，供设置页/审计展示真实状态。"""
    return tuple(evaluate(port, user_id, scope) for scope in CONSENT_SCOPES)


__all__ = ["SCOPE_STATUS", "GateDecision", "evaluate", "all_for_user"]
