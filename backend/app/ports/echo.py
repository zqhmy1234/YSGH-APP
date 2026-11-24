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
    ``peek`` 是只读候选（不写 EchoHistory、不消耗当天名额），供 agent 回响意图用。
    """

    def today(self, user_id: str, *, role: str = "owner") -> EchoToday | None: ...

    def peek(self, user_id: str, *, role: str = "owner") -> EchoToday | None: ...

    def dismiss(self, user_id: str, content_id: str) -> bool: ...  # 幂等：False=已划过

    def get_preference(self, user_id: str) -> EchoPreference: ...

    def set_preference(self, user_id: str, patch: dict) -> EchoPreference: ...
