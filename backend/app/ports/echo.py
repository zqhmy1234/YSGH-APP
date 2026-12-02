"""EchoPort: today / preferences / exclusions. Silent by default."""

from __future__ import annotations

from typing import Literal, Protocol, runtime_checkable

EchoStatus = Literal["ok", "suppressed", "no_candidate", "unavailable"]


# 契约修正（2026-11-25）：原 EchoCandidate/EchoResult 是设计幻想——真实实现
# ``get_today_echo`` 返回 7 字段 dict（对齐 schemas.echo.EchoTodayOut）或 None，
# 没有 score/why_now/suppressed_reason。按实现修正，不造幻想 DTO。
EchoToday = dict  # {content_id, content_type, text, taken_at, place, echo_date, fingerprint}
EchoPreference = dict  # {enabled, quiet_start, quiet_end, max_per_day, channels, role_visibility}


@runtime_checkable
class EchoPort(Protocol):
    """B4 回响端口（合并八闸，2026-11-24）。

    闸4「角色可见」占位参数 ``role``：**本期不实现**（依赖 B8 家庭域），
    实现须忽略该参数，不得假装做了权限判定。默认 "owner"（本人端唯一形态）。
    2026-11-25 返工：today/peek 是"判定+编排"（L3 业务规则，
    api/rules/echo.py），不在 Port 契约里——Port 只暴露数据操作能力。
    """

    def dismiss(self, user_id: str, content_id: str) -> bool: ...  # 幂等：False=已划过

    def get_preference(self, user_id: str) -> EchoPreference: ...

    def set_preference(self, user_id: str, patch: dict) -> EchoPreference: ...

    def compare_cross_year(self, user_id: str) -> dict | None:
        """同场景跨年对比（第 14 项 A）：无配对返回 None；不消耗回响名额。"""
        ...
