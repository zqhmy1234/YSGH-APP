"""CrisisPort: T1/T2/T3 assessment. T3 short-circuits before the agent."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Protocol, runtime_checkable

CrisisLevel = Literal["none", "t1", "t2", "t3"]


@dataclass(frozen=True)
class CrisisSignal:
    level: CrisisLevel
    reason: str = ""
    resources: tuple[str, ...] = ()


@dataclass(frozen=True)
class CrisisRecord:
    level: CrisisLevel
    record_status: Literal["recorded", "failed", "not_applicable"]
    escalation_note: str = ""


@runtime_checkable
class CrisisPort(Protocol):
    """CrisisPort 只暴露持久化能力（2026-11-25 返工）。

    T1/T2/T3 等级判定是业务规则，归 L3（api/rules/crisis.py），不在契约里——
    Port 只描述"能做什么"（记一条危机事件），不描述"怎么判定"。
    """

    def record(self, user_id: str, signal: CrisisSignal) -> CrisisRecord: ...
