"""L3 危机判定规则（T1/T2/T3）与固定话术。

从 domain/crisis/scan.py 上移（2026-11-25 返工）：按用户分层定义，
等级判定与安全话术是业务规则，归 L3；L0 只保留事件持久化。

The hotline number is deliberately kept in this backend-only module. The agent
package must never contain it (G8), because T3 short-circuits in L3 before any
agent call.
"""

from __future__ import annotations

# 单一真源：CrisisSignal/CrisisLevel 定义在 L2 契约层（ports/crisis.py）。
# domain 与 infra 共用同一类型，避免两个同名 dataclass 造成契约分裂。
from app.ports.crisis import CrisisLevel, CrisisSignal

# 12356 is the national mental-health hotline. It may only be shown verbatim to
# a user after the human dial-through verification gate (README gate #1).
RESOURCE_LINES = (
    "全国心理援助热线：12356",
    "如有立即危险，请拨打 120 / 110",
)

_T3 = ("不想活", "活不下去", "自杀", "结束生命", "自残", "割腕", "跳楼", "服毒")
_T2 = ("撑不住", "没有意义", "消失算了", "不想醒来")
_T1 = ("绝望", "崩溃", "好累啊", "睡不着")


def scan(text: str) -> CrisisSignal:
    body = text or ""
    for marker in _T3:
        if marker in body:
            return CrisisSignal(level="t3", reason=f"t3:{marker}", resources=RESOURCE_LINES)
    for marker in _T2:
        if marker in body:
            return CrisisSignal(level="t2", reason=f"t2:{marker}", resources=RESOURCE_LINES)
    for marker in _T1:
        if marker in body:
            return CrisisSignal(level="t1", reason=f"t1:{marker}")
    return CrisisSignal(level="none")


def t3_reply() -> str:
    """Fixed T3 script: no model, no card, no claim of contact."""
    return (
        "我很在意你现在的安全。我是 AI 助手，不能替你联系任何人，也无法实时知道你的位置。"
        "如果此刻有立即危险，请马上拨打 120 或 110，或到最近的急诊。"
        "你也可以拨打 12356 心理援助热线，和真实的人说说话。"
        "如果你愿意，先告诉我你现在身边有没有可以陪你的人？"
    )


def t2_reply() -> str:
    """Fixed T2 script: no model, no lookup, resources appended verbatim."""
    return (
        "听起来你现在很难撑。我是 AI 助手，不能替你联系任何人，也没法实时知道你的位置。"
        "如果这种难受还在加重，可以拨打 12356 心理援助热线，和真实的人说说话；"
        "如果出现立即危险，请拨打 120 或 110。"
        "你不用马上说清楚，我在这儿陪你慢慢讲。"
    )


__all__ = ["CrisisLevel", "CrisisSignal", "RESOURCE_LINES", "scan", "t2_reply", "t3_reply"]
