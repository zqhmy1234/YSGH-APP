"""Prompt assembly（档1 重写后）: one whole person, then laws, then how she works.

设计依据：docs/harness/档1_提示词精简_20261126.md（重写后的层序、值域归属与取舍）。

最终层序（一句话）：
    在场的人 → 铁律（R1–R8）→ 怎么做事 → 打标 → 怎么回 → 记人（六维）
    → 关于对方 → 这一次的关系 → 这一轮 → 这一轮消息的性质（条件段）

**分工原则（本次重写的核心）**：
  · **值域进 schema**：category 七选一 / mood 八选一 / topics 十三类 / content_format、
    六维的 origin 十选一 / side 六选一 / exchange 四轴 / phase_events 七值——这些
    在 `tools/*.py` 的 docstring 里已经有了，sp 不再抄。模型调工具时自然看到，且不会两处不一致。
  · **判定进 prompt**：库分流、七条分类判定、情绪取最强、主题边界（健康不含饮食）、
    图片分流、语音前缀、改旧记忆的 superseded_by 链、回执形状——这些 schema 里没有。
  · **优先级靠结构，不靠声明**：铁律在 sp 首段且自述不可覆盖；`BRIEF_HEADER` 在
    【这一轮】段首自述"不换人、不改流程与枚举"。原 `COVERAGE_DECLARATION`（317 字）已删。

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

# 4.2 段首：把「本轮说明的效力边界」压成一句，贴在它真正起作用的位置。
# 旧实现是 317 字的收尾声明（COVERAGE_DECLARATION），用「完全不可推翻/可覆盖」
# 四条逐项仲裁，并引用上文段名——段名一改就静默失效。这里只保留两个真正会
# 被违反的约束：不许换人、不许改流程与封闭枚举。
BRIEF_HEADER = "【这一轮】只改变这一轮的说法，不换人、不改打标流程与封闭枚举。"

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
        care_context: Any = None,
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
        care_block = self._render_care(care_context)
        if care_block:
            blocks.append(care_block)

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
        """第 4.2 位：七段白名单合成**一段**；message_id 无渲染入口。

        档1：七段原本各占一个【】标题，与铁律/流程段处在同一视觉层级——
        模型要判断"这 7 条里哪几条是命令"。合成一段后，段数从 11 降到 8，
        「这一轮」变成一个整体对象，效力边界只在段首声明一次。
        """
        brief = _as_mapping(response_brief)
        if not brief:
            return ""
        lines = [
            f"{label}：{value}"
            for key, label in BRIEF_FIELDS
            if (value := _clipped(brief.get(key), MAX_BRIEF_CHARS))
        ]
        if not lines:
            return ""
        return "\n".join([BRIEF_HEADER, *lines])

    def _render_care(self, care_context: Any) -> str:
        """第 4.3 位（第 6 项）：系统转述的情绪观察——**只给规矩，不放任何文案**。

        为什么必须显式标出消息性质：sp 的通用条款是「用户分享情绪 → save_memory」
        且保存成功要回一行回执；若不标出，模型会把代发的观察当用户倾诉，写一条假记忆
        并回保存确认——"Agent 主动想起你"的人感当场破功。

        **档1（2026-11-26）：sp 里那条同义常驻段已删除，这里是唯一真源。**
        原因是常驻版本没有触发条件——它写"接下来这条消息是系统转述的"，却每轮都在，
        模型无从判断当前这轮适不适用，可能把用户真实倾诉误判为代发而拒绝落库。
        条件渲染天然只在该生效的轮次出现。

        `care_observation` 为假时返回空串 ⇒ 普通对话 prompt 与改造前逐字一致。
        """
        care = _as_mapping(care_context)
        if not care or not bool(care.get("care_observation")):
            return ""
        lines = [
            "【这一轮消息的性质】接下来这条消息是系统转述的情绪观察，不是用户亲口说的。",
            "- 不要调用 save_memory，不要回保存格式，也不要把这条当成一条记忆去记录。",
            "- 只按当下情境温暖回应；不要说「检测到」「那段语音」，不要提及检测或录音过程。",
        ]
        level = _clipped(care.get("crisis_level"), 16)
        if level in ("t1", "t2", "t3"):
            lines.append("- 危机等级为谨慎陪伴档：不追问原因、不评判、不转移话题，只稳稳陪着。")
        tier = _clipped(care.get("cadence_tier"), 16)
        if tier == "normal":
            lines.append("- 措辞档位：可以自然地关心一句，问问对方现在怎么样。")
        elif tier == "light":
            lines.append("- 措辞档位：只轻问候，一小句即可，不展开追问。")
        elif tier == "companion":
            lines.append("- 措辞档位：只陪伴不追问，不要求对方回复或解释。")
        # 文案本身由 backend 附在消息正文里；此处刻意不出现任何模板原文。
        return "\n".join(lines)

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
    "BRIEF_HEADER",
    "MAX_PERSONA_PROMPT_CHARS",
    "PromptAssembler",
    "PromptPersonaView",
]
