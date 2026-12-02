"""PersonaPort: user-owned relationship choices and role card.

契约修正（2026-11-25）：原 ports_extra.py 的 PersonaPort.snapshot(user_id)->dict
与 set_active(user_id, role_id)->int 是幻想——真实实现是 domain/persona 的
PersonaSnapshot + snapshot_from_row/apply_update，写路径走完整三道选择题+角色卡，
不存在"只 set_active"入口。修契约对齐真实能力。

DTO（PersonaSnapshot/RelationshipChoices）真源在 domain/persona/service.py——
它们是稳定的数据模型（非 API DTO），L2 直接引用，避免复制成第二套类型。

2026-12-01 边界修复：`cards()` 把「角色卡静态目录」纳入端口。L3 端点只需要
显示名做重名判定，不该为了一个只读常量直连 L0 实现模块（PersonaPort 切片后
L3 直调 domain.persona.service 会被依赖门禁判违规）。实现仍复用 domain 里的
单一真源，端口只是把只读访问显式化，不复制常量、不改行为。
"""
from __future__ import annotations

from typing import Protocol, runtime_checkable

from app.domain.persona.service import PersonaCard, PersonaSnapshot, PersonaUpdate


@runtime_checkable
class PersonaPort(Protocol):
    def snapshot(self, user_id: str) -> PersonaSnapshot: ...

    def update(self, user_id: str, patch: PersonaUpdate) -> PersonaSnapshot: ...

    def cards(self) -> tuple[PersonaCard, ...]:
        """角色卡静态目录（只读）。L3 用它做「不是生活里的人」的重名判定。"""
        ...
