"""GuardPort: generated-text safety screening (allow / mask / reject).

契约修正（2026-11-25）：原 check_input/check_output → GuardVerdict
(action=allow/mask/reject/handoff) 是幻想——零调用方，handoff 从未实现。
真实实现是 services/llm_ops/output_guard.py 的 screen_generated / rule_screen，
被 chat + 3 个服务调用，返回 dict{pass,action,matched,categories,detector,reason}。
按真实能力修契约；护栏属安全约束（非产品策略），实现留 L0（用户拍板）。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal, Protocol, runtime_checkable

# 两条判定路的 action 取值域并集：
#   llm_screen → verdict_action() 产出 allow/mask/reject；
#   rule_screen → check_sensitive() 原始产出 pass/mask/reject（"pass" 即放行）。
# 契约必须容纳两者，否则 rule_screen 放行时把 "pass" 塞进来类型不符（审判抓到）。
GuardAction = Literal["allow", "pass", "mask", "reject"]


@dataclass(frozen=True)
class GuardVerdict:
    """护栏判定——字段对齐真实 output_guard dict（单一真源）。"""
    passed: bool
    action: GuardAction = "allow"
    detector: str = ""
    reason: str = ""
    matched: tuple[str, ...] = ()  # sensitive_words 产出的是词字符串列表
    categories: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        """回兼容既有 dict 消费口径（调用方读 verdict['pass']）。"""
        return {
            "pass": self.passed,
            "action": self.action,
            "detector": self.detector,
            "reason": self.reason,
            "matched": list(self.matched),
            "categories": list(self.categories),
        }

    def __getitem__(self, key: str) -> Any:
        """dict 式访问兼容层——既有 4 处调用方读 verdict['pass'] 等，无需改动。"""
        return self.as_dict()[key]


@runtime_checkable
class GuardPort(Protocol):
    """对齐 L0 output_guard.py 的两个真实入口（无转发壳）。"""
    def screen_generated(self, text: str, *, deep: bool = False) -> GuardVerdict: ...

    def rule_screen(self, text: str) -> GuardVerdict: ...
