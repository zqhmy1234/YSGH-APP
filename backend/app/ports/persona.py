"""PersonaPort: user-owned relationship choices and role card.

契约修正（2026-11-25）：原 ports_extra.py 的 PersonaPort.snapshot(user_id)->dict
与 set_active(user_id, role_id)->int 是幻想——真实实现是 domain/persona 的
PersonaSnapshot + snapshot_from_row/apply_update，写路径走完整三道选择题+角色卡，
不存在"只 set_active"入口。修契约对齐真实能力。

DTO（PersonaSnapshot/RelationshipChoices）真源在 domain/persona/service.py——
它们是稳定的数据模型（非 API DTO），L2 直接引用，避免复制成第二套类型。
"""
from __future__ import annotations

from typing import Protocol, runtime_checkable

from app.domain.persona.service import PersonaSnapshot, PersonaUpdate


@runtime_checkable
class PersonaPort(Protocol):
    def snapshot(self, user_id: str) -> PersonaSnapshot: ...

    def update(self, user_id: str, patch: PersonaUpdate) -> PersonaSnapshot: ...
