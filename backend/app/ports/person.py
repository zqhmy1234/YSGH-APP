"""PersonPort: only user-confirmed persons; no AI-inferred rows."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Literal, Protocol, runtime_checkable

Epistemic = Literal["user_confirmed", "imported"]


@dataclass(frozen=True)
class Person:
    person_id: str
    user_id: str
    display_name: str
    relation: str = "other"
    birth_date: date | None = None
    source: str = "user"
    confidence: float = 1.0
    epistemic: Epistemic = "user_confirmed"


@runtime_checkable
class PersonPort(Protocol):
    def get(self, user_id: str, person_id: str) -> Person | None: ...

    # §3.2 的 cursor 分页在真实查询里不存在（只有 limit）——删掉而非伪造。
    def list(self, user_id: str, *, limit: int = 50) -> list[Person]: ...

    # 参数与 L1 create_person 对齐：user_id 单独传，不把整个 DTO 塞进来
    # （DTO 里的 person_id 由 DB 生成，调用方不该提供）。
    def create(
        self,
        user_id: str,
        *,
        display_name: str,
        idempotency_key: str,
        relation: str = "other",
        birth_date: date | None = None,
        notes: str = "",
        source: str = "user",
        epistemic: str = "user_confirmed",
    ) -> Person: ...

    def soft_delete(self, user_id: str, person_id: str) -> bool: ...
