"""L3 业务规则：AI 角色卡关系段落渲染（2026-11-25 从 domain 上移）。

按用户分层：relationship_note 决定"AI 怎么跟用户说话"——产品策略判定，
归 L3。domain/persona 保留数据模型（PersonaSnapshot/RelationshipChoices）
与选项常量（RELATIONSHIP_QUESTIONS/ROLE_CARD_OPTIONS），不含策略。

逻辑逐字复制自 domain/persona/service.py，无删减。
"""
from __future__ import annotations

from app.domain.persona import RELATIONSHIP_QUESTIONS, RelationshipChoices


def relationship_note(choices: RelationshipChoices) -> str:
    """Compose the full paragraph that reaches the Agent; never a label list."""
    initiative = RELATIONSHIP_QUESTIONS[0]["options"][choices.initiative]
    density = RELATIONSHIP_QUESTIONS[1]["options"][choices.density]
    advice = RELATIONSHIP_QUESTIONS[2]["options"][choices.advice_bias]
    return f"这一次，{initiative} {density} {advice}"


def directive(choices: RelationshipChoices) -> str:
    """Backward-compatible name for callers/tests that still import ``directive``."""
    return relationship_note(choices)


__all__ = ["relationship_note", "directive"]
