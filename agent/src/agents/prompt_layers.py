"""Prompt assembly v2 (人格主语版): one whole person first, then her boundaries.

设计依据：docs/harness/上下文组装重构设计.md §1 / §5。

最终层序（一句话）：
    在场的人 → 这个人的界线/做的事/归档知识（公共基座 sp） → 关于对方
    → 这一次的关系 → 这一轮的七段说明 → 适用边界声明

装配器签名**没有** role_id / version / message_id 入参：元数据走 side channel，
这里想渲染也拿不到。渲染后再做一次 fail-closed 断言，防旧文案/旧调用方夹带 ID。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Mapping

from yishu.observability import log_event

logger = logging.getLogger("yishu.agent.prompt_layers")

MAX_PERSONA_PROMPT_CHARS = 1200
MAX_NOTE_CHARS = 1200
MAX_BRIEF_CHARS = 600
MAX_DIGEST_CHARS = 600

# agent 侧的 PromptPersonaView 镜像（backend/domain/persona/cards.py 同名结构）。
# 两个服务独立部署，不能跨进程 import；字段白名单必须逐字一致。
# 注意：sp 基座里允许出现 message_id/ID 这类**概念词**（原稿 U021 要求模型不得编造
# 这些字段）；禁止的是具体英文卡 ID、旧标题与字段名 role_id/brief_id 本身。
_FORBIDDEN_ID_FIELDS = frozenset({"role_id", "brief_id"})


@dataclass(frozen=True)
class PromptPersonaView:
    """模型可见的唯一 persona 形状；结构上不含任何英文 ID/版本字段。"""

    display_name: str = ""
    persona_prompt: str = ""

    def __post_init__(self) -> None:
        text = self.persona_prompt.strip()
        if not text:
            raise ValueError("人格片不能为空：第 1 段必须有完整的人在场")
        if len(text) > MAX_PERSONA_PROMPT_CHARS:
            # 不静默截断：宁可 fail-closed，也不重演"210 行卡被砍到第 57 行"事故。
            raise ValueError(
                f"人格片 {len(text)} 字超过 {MAX_PERSONA_PROMPT_CHARS} 字上限，拒绝截断"
            )

    def describe(self) -> str:
        """整块渲染：不拆段、不改词、不追加标识。"""
        return self.persona_prompt.strip()

    @classmethod
    def from_mapping(cls, data: Any) -> PromptPersonaView | None:
        """从 ctx.persona 只取白名单键；审计字段即使混进来也在这里被丢弃。

        兼容旧调用方：无嵌套 ``prompt_view`` 时读顶层 ``role_card_text``，
        但绝不从 ``role_id`` 反推人格（ID 冒充人格是旧实现的核心缺陷）。
        """
        mapping = _as_mapping(data)
        if not mapping:
            return None
        nested = _as_mapping(mapping.get("prompt_view"))
        source = nested if nested else mapping
        text = source.get("persona_prompt")
        if text is None:
            text = source.get("role_card_text")
        if not isinstance(text, str) or not text.strip():
            return None
        name = source.get("display_name")
        return cls(
            display_name=str(name).strip() if name else "",
            persona_prompt=text,
        )


# brief 组内新序（设计 §5.1）：事实与确定性 → 感知与需求 → 本轮禁令 → 表达方式。
BRIEF_FIELDS: tuple[tuple[str, str], ...] = (
    ("what_she_heard", "她听见的原话"),
    ("how_sure_she_is", "她有多确定"),
    ("what_she_sees", "这一轮她看见什么"),
    ("what_they_need", "这一轮对方更需要什么"),
    ("what_she_avoids", "她这一轮尤其不能做什么"),
    ("how_she_begins", "她第一句怎么做"),
    ("how_much_she_says", "她这一轮说多长"),
)

# 4.3 静态收尾段：逐字写入 prompt（设计 §5.2），声明本身不可覆盖。
COVERAGE_DECLARATION = """【本轮说明的适用边界】
- 完全不可推翻：上文「你不可逾越的界线」（语言、能力范围、不编造、不替对方决定、隐私、V3 封闭枚举、ID 与证据不得编造）以及"画像未授权或信息不足时不得推断用户偏好"的禁令。下文任何说明与之冲突时，一律以上文界线为准。
- 不可推翻、可细化：上文「你替对方做的事」的流程与格式，以及「你归档用的知识」的封闭枚举。本轮说明只能在这一流程与枚举内选择具体参数和措辞。
- 可覆盖：上文角色卡之外的默认语气与节奏。本轮「这一次的关系」与下列七段可以更具体地规定开场、长度与禁忌；同一层级内，本轮说明优先于默认描述。
- 身份不参与覆盖：第一段确立的在场者始终是你；本轮说明只改变这个人的具体做法，不更换这个人。"""

# 旧 renderer 的标题与全部英文卡 ID：命中即说明旧路径/旧数据泄漏进 prompt。
_LEAK_MARKERS: tuple[str, ...] = (
    "【本轮角色标识】",
    "【角色卡版本】",
    "【本轮人设】",
    "【本轮关系约定】",
    "gentle-friend",
    "memory-companion",
    "quiet-listener",
    "storyteller",
    "grandchild-proxy",
    "family-album-guide",
    "yiguang",
)


def _as_mapping(value: Any) -> dict[str, Any]:
    """Accept dicts and pydantic models (backend sends ``model_dump()``)."""
    if isinstance(value, Mapping):
        return dict(value)
    if value is None:
        return {}
    if hasattr(value, "model_dump"):
        dumped = value.model_dump()
        return dumped if isinstance(dumped, dict) else {}
    return {}


def _clipped(value: Any, limit: int) -> str:
    text = str(value or "").strip()
    return text[:limit]


class PromptAssembler:
    """按 §1 层序把静态基座与每请求字段拼成一份通顺的 system prompt。"""

    def assemble(
        self,
        sp_base: str,
        view: PromptPersonaView | None = None,
        relationship_note: Any = None,
        profile_digest: Any = None,
        response_brief: Any = None,
    ) -> str:
        """装配并返回完整 prompt；任一泄漏命中即 fail-closed。"""
        blocks: list[str] = []
        persona_block = self._render_persona_block(view)
        if persona_block:
            blocks.append(persona_block)
        base = str(sp_base or "").strip()
        if base:
            blocks.append(base)
        digest_block = self._render_digest(profile_digest)
        if digest_block:
            blocks.append(digest_block)
        note_block = self._render_note(relationship_note)
        if note_block:
            blocks.append(note_block)
        brief_block = self._render_brief(response_brief)
        if brief_block:
            blocks.append(brief_block)
        blocks.append(COVERAGE_DECLARATION)

        prompt = "\n\n".join(blocks)
        self._assert_no_leak(prompt)
        return prompt

    def _render_persona_block(self, view: PromptPersonaView | None) -> str:
        """第 1 段：完整人格片整块；不截断、不加标题、不写英文 ID。"""
        if view is None:
            return ""
        return view.describe()

    def _render_digest(self, profile_digest: Any) -> str:
        """第 3 位（关于对方）：只呈现事实；不足/未授权给与禁令一致的状态提示。"""
        digest = _as_mapping(profile_digest)
        if not digest:
            return ""
        status = _clipped(digest.get("status"), 32) or "unavailable"
        text = _clipped(digest.get("text"), MAX_DIGEST_CHARS)
        if status == "ok" and text:
            body = text
        elif status == "insufficient_data":
            body = "当前画像信息不足，不据此推断用户偏好。"
        else:
            body = "用户未授权个性化画像用途，不要使用画像信息。"
        return f"【关于对方】{body}"

    def _render_note(self, relationship_note: Any) -> str:
        """第 4.1 位（这一次的关系）：位于画像之后、brief 之前。"""
        note = _clipped(relationship_note, MAX_NOTE_CHARS)
        return f"【这一次的关系】{note}" if note else ""

    def _render_brief(self, response_brief: Any) -> str:
        """第 4.2 位：七段白名单，按 §5.1 新序；message_id 无渲染入口。"""
        brief = _as_mapping(response_brief)
        if not brief:
            return ""
        if not any(_clipped(brief.get(key), MAX_BRIEF_CHARS) for key, _ in BRIEF_FIELDS):
            return ""
        lines = [f"【{label}】{_clipped(brief.get(key), MAX_BRIEF_CHARS)}" for key, label in BRIEF_FIELDS]
        return "\n".join(line for line in lines if line.split("】", 1)[1])

    def _assert_no_leak(self, prompt: str) -> None:
        """渲染后硬断言：英文卡 ID / 旧标识标题一律不得进入 prompt。"""
        hits = sorted({marker for marker in _LEAK_MARKERS if marker in prompt})
        if hits:
            log_event(
                "prompt_leak_blocked",
                level=logging.ERROR,
                hits=",".join(hits)[:200],
                chars=len(prompt),
            )
            raise ValueError(f"prompt 含禁止泄漏的标识/旧标题：{hits}")
        # 二次防御：字段名的字面量也不许出现在给模型的正文里。
        for field in _FORBIDDEN_ID_FIELDS:
            if field in prompt:
                log_event("prompt_leak_blocked", level=logging.ERROR, hits=field, chars=len(prompt))
                raise ValueError(f"prompt 含禁止泄漏的字段名：{field}")


__all__ = [
    "BRIEF_FIELDS",
    "COVERAGE_DECLARATION",
    "MAX_PERSONA_PROMPT_CHARS",
    "PromptAssembler",
    "PromptPersonaView",
]
