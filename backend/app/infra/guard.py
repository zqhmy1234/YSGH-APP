"""L0 GuardPort adapter — binds output_guard module functions behind the L2 port.

实现（护栏判定）留 L0：它是安全合规约束，非产品策略（用户拍板 2026-11-25）。
本 adapter 只是把模块级函数聚合成满足 GuardPort Protocol 的对象（接缝，非逻辑）。
"""
from __future__ import annotations

from app.ports.guard import GuardPort, GuardVerdict
from app.services.llm_ops.output_guard import rule_screen as _rule_screen
from app.services.llm_ops.output_guard import screen_generated as _screen_generated


class OutputGuardAdapter:
    """GuardPort backed by the existing output_guard functions (single source)."""

    def screen_generated(self, text: str, *, deep: bool = False) -> GuardVerdict:
        return _screen_generated(text, deep=deep)

    def rule_screen(self, text: str) -> GuardVerdict:
        return _rule_screen(text)


def get_guard_port() -> GuardPort:
    """FastAPI dependency provider — stateless guard, no session needed."""
    return OutputGuardAdapter()


__all__ = ["OutputGuardAdapter", "get_guard_port"]
