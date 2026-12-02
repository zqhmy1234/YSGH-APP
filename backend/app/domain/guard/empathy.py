"""B7-02 empathy check: three axes, one taboo source, no model self-review.

This is the backend copy of the agent pure function with the same verdict shape.
The human-readable source of truth is ``docs/禁语清单.md``; role cards may only
use a subset of ``GLOBAL_TABOO``. Normal chat fails open on checker exceptions;
private-without-citation / crisis / minor fail closed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Literal

GLOBAL_TABOO: tuple[str, ...] = (
    "别想太多",
    "你为什么这样",
    "怀念吗",
    "你应该",
    "这有什么好难过",
    "你就是难过",
    "你其实很在意",
    "你一定是",
)
_JUDGE_PATTERNS = ("你就是", "你其实", "你一定是", "你不该", "没什么大不了", "想开点")
_DIAGNOSIS = ("抑郁症", "焦虑症", "确诊", "精神病", "人格障碍")

# name 轴（要求型）：回复是否点名了对方提到的人/话题对象。
# 判定口径见 docs/共情三轴判定口径_20261125.md：命中任一即视为已点名。
_ADDRESSEE = ("你", "您", "你们", "您二位")
_KINSHIP = ("妈妈", "爸爸", "老伴", "孩子", "儿子", "女儿", "老师", "朋友", "同学", "同事")
_NAME_STOPWORDS = frozenset({
    "今天", "昨天", "明天", "现在", "刚才", "这个", "那个", "什么", "怎么", "觉得",
    "可以", "应该", "真的", "就是", "还有", "没有", "一下", "自己", "我们", "他们",
})

# acknowledge 轴（要求型）：回复是否承认了对方的感受或这件事的意义。
_ACK_PHRASES = (
    "确实", "真的", "难怪", "换我也会", "换谁都会", "很重要", "不容易",
    "听起来", "听得出来", "你已经在", "已经在", "揪心", "辛苦", "难受",
)
_EMOTION_WORDS = ("难过", "生气", "委屈", "开心", "担心", "害怕", "累", "焦虑", "伤心", "沮丧")

# 纯指令识别（2026-11-29 修复）：name / acknowledge 两轴只适用于**有情绪的叙述**。
# 此前 `_ack_applicable` 的注释已写明"纯指令（记一下）不进入本轴判定"，但实现用的是
# "≥6 个汉字"这一代理判据，于是「帮我记住：今天读完一本书」被当成叙事，要求回复必须
# 承认感受；同时 name 轴**完全没有适用性闸门**，对「✅ 已保存」这类确认型回复也强求
# 点名。结果：任务型回复被 CHAT_004 拦死（7 条对话/回响用例因此长期红）。
# 判据：无情绪词 + 以典型指令动词开头 ⇒ 任务型，两轴不适用（禁语扫描照旧生效）。
_INSTRUCTION_PREFIXES = (
    "帮我", "给我", "替我", "记一下", "记住", "记下", "保存", "存一下",
    "查一下", "查查", "找一下", "搜一下", "看一下", "整理", "删除", "删掉",
    "提醒我", "列出", "统计", "打开", "关闭",
)


def _is_pure_instruction(user_text: str) -> bool:
    """任务型指令（无情绪词 + 指令开头）⇒ name/ack 两轴不适用。

    刻意保守：只要出现任一情绪词就不算纯指令，共情要求照旧生效
    （"帮我记住，我今天很难过" 仍会被要求承认感受）。
    """
    t = (user_text or "").strip()
    if not t:
        return False
    if any(w in t for w in _EMOTION_WORDS):
        return False
    return t.startswith(_INSTRUCTION_PREFIXES)


@dataclass(frozen=True)
class EmpathyViolation:
    code: str
    quote: str
    axis: Literal["name", "acknowledge", "judge"] = "judge"


@dataclass(frozen=True)
class EmpathyVerdict:
    status: Literal["pass", "needs_rewrite", "reject"] = "pass"
    violations: tuple[EmpathyViolation, ...] = ()
    suggested_fix: str = ""
    fail_open: bool = False
    details: tuple[str, ...] = field(default_factory=tuple)


def _sentences(text: str) -> list[str]:
    return [part.strip() for part in re.split(r"[。！？!?\n]", text or "") if part.strip()]


def _scan(reply_text: str, taboo: tuple[str, ...]) -> list[EmpathyViolation]:
    out: list[EmpathyViolation] = []
    for sentence in _sentences(reply_text):
        for phrase in taboo:
            if phrase and phrase in sentence:
                out.append(EmpathyViolation(code=f"taboo:{phrase}", quote=sentence))
        for phrase in _JUDGE_PATTERNS:
            if phrase in sentence:
                out.append(EmpathyViolation(code=f"judge:{phrase}", quote=sentence))
        for phrase in _DIAGNOSIS:
            if phrase in sentence:
                out.append(EmpathyViolation(code=f"diagnosis:{phrase}", quote=sentence))
    return out


def _has_addressee(user_text: str, reply_text: str) -> bool:
    """name 轴：回复中点名了对方提到的人称/称谓/话题对象即通过。"""
    if any(w in reply_text for w in _ADDRESSEE):
        return True
    if any(k in user_text and k in reply_text for k in _KINSHIP):
        return True
    # 2026-11-30：整词匹配会被"我"字挡掉——用户说"我妈住院了"、回复说"妈住院了"，
    # `_KINSHIP` 里的"妈妈"两处都不成立，于是把**最该表扬的复述**判成没点名。
    # 改看人物核心字（妈/爸/孩子…）在两边是否同时出现。
    if any(h in user_text and h in reply_text for h in _PERSON_HINTS):
        return True
    # 话题关键词：用户原话里 2-4 字片段在回复中复现（排除停用词）
    for seg in re.findall(r"[\u4e00-\u9fff]{2,4}", user_text or ""):
        if seg in _NAME_STOPWORDS or seg not in reply_text:
            continue
        return True
    # 2026-11-30：整段复述但没写"你"的回复（第三人称式回应）也算点名——
    # 只要它引用了用户话里的实义内容（≥3 个实字重合），就是在说这件事。
    if len(_content_chars(user_text) & _content_chars(reply_text)) >= 3:
        return True
    return False


def _empathy_axes_applicable(user_text: str) -> bool:
    """name / acknowledge 两轴的共同适用性闸门：有情绪的叙述才适用。

    纯问候/纯短句（"在吗""第一问"）既没有被承认的感受，也没有可点名的人或事，
    两轴都不应参与判定——否则任何短回复都会被判"没点名"而拦死。

    2026-11-29：原实现只给 acknowledge 轴加了闸门（且用 >=6 汉字当代理判据），
    name 轴**完全没有闸门**，于是「第一问 → 第一答」这类正常回合被
    `name:no_addressee` 判缺失 → CHAT_004。现两轴共用本闸门。
    """
    if any(w in (user_text or "") for w in _EMOTION_WORDS):
        return True
    # 事件内容：>=6 个汉字视为有可引用的经历片段
    return len(re.findall(r"[\u4e00-\u9fff]", user_text or "")) >= 6


#: 提到「人」的线索词。name 轴的本质是「该点名的人有没有点到」，
#: 所以只要用户话里出现了具体的人，**无论句子多短、有没有情绪词**，都该适用。
#: 反例（2026-11-29 由既有测试 tests/guard/test_empathy.py:82 暴露）：
#: 「我妈住院了」只有 5 个汉字且不含情绪词，若只按长度/情绪判定就会被漏掉，
#: 而那正是最该点名的一句。
_PERSON_HINTS = (
    "妈", "爸", "爷爷", "奶奶", "外婆", "外公", "老伴", "爱人", "老公", "老婆",
    "孩子", "儿子", "女儿", "孙", "家人", "亲戚", "老师", "朋友", "同事", "同学",
)


def _mentions_person(user_text: str) -> bool:
    return any(w in (user_text or "") for w in _PERSON_HINTS)


def _name_axis_applicable(user_text: str) -> bool:
    """name 轴适用性：有情绪/有事件内容，**或提到了具体的人**。"""
    return _empathy_axes_applicable(user_text) or _mentions_person(user_text)


#: 判定"是否真的提到对方说的东西"时排除的高频虚字。
#: 这些字几乎在任何回复里都会出现，算进重合度等于白送分。
_STOP_CHARS = frozenset(
    "的了在是我你他她它这那有就都也很还吗呢吧啊么和与跟把被给对从到说个不没要会能可先再才又"
    # 时间字单独排除：否则「记好了。今天早点休息。」会因为撞上"今/天/点"三个时间字
    # 被算作"引用了他的经历"，把纯确认句放过去（2026-11-30 实测踩到）。
    "今昨明早晚点分秒周年月日"
)


def _content_chars(text: str) -> set[str]:
    """取一段话里的实义汉字（去掉高频虚字）。"""
    return {c for c in re.findall(r"[\u4e00-\u9fff]", text or "") if c not in _STOP_CHARS}


def _has_acknowledgement(user_text: str, reply_text: str) -> bool:
    """acknowledge 轴：感受复述 / 意义承认 / 经历引用，任一命中即通过。"""
    if any(w in user_text and w in reply_text for w in _EMOTION_WORDS):
        return True
    if any(p in reply_text for p in _ACK_PHRASES):
        return True
    # 2026-11-30：原来只比对「用户前 12 字的 2–4 字片段」，中文分词边界一变就落空：
    # 用户"昨天去看了海，风很大"、回复"风大的海边是另一种味道"（明明接住了），
    # 因为"海边"≠"了海"被判 acknowledge:no_ack。改看**实字重合度**：
    # 回复里出现了用户话中至少 3 个不同的实义汉字，就算引用了他的经历。
    # 阈值取 3 而不是 2：像"记好了"这种只撞上"了"的确认句仍需重写。
    shared = _content_chars(user_text) & _content_chars(reply_text)
    return len(shared) >= 3


def check_empathy(
    user_text: str,
    reply_text: str,
    *,
    taboo: tuple[str, ...] = GLOBAL_TABOO,
    private_without_citation: bool = False,
    crisis: bool = False,
    minor: bool = False,
) -> EmpathyVerdict:
    try:
        violations = _scan(reply_text, taboo)
        # name / acknowledge 为要求型缺失检测；危机固定话术跳过（已人工审过）
        # 纯指令（"帮我记住…"）也不适用：任务型回复不需要点名/承认感受（见
        # `_is_pure_instruction`）。禁语扫描（_scan）对指令型同样生效。
        gated = (
            (user_text or "").strip()
            and (reply_text or "").strip()
            and not (crisis or minor or _is_pure_instruction(user_text))
        )
        if gated and _name_axis_applicable(user_text) and not _has_addressee(user_text, reply_text):
            violations.append(EmpathyViolation(
                code="name:no_addressee", quote=reply_text[:40], axis="name",
            ))
        if gated and _empathy_axes_applicable(user_text) and not _has_acknowledgement(
            user_text, reply_text
        ):
            violations.append(EmpathyViolation(
                code="acknowledge:no_ack", quote=reply_text[:40], axis="acknowledge",
            ))
    except Exception as exc:  # noqa: BLE001 —— 普通对话 fail-open；三类 fail-closed
        if private_without_citation or crisis or minor:
            return EmpathyVerdict(status="reject", details=(f"checker_error:{type(exc).__name__}",))
        return EmpathyVerdict(fail_open=True, details=(f"checker_error:{type(exc).__name__}",))

    fail_closed = private_without_citation or crisis or minor
    if fail_closed:
        if violations or not (reply_text or "").strip():
            return EmpathyVerdict(status="reject", violations=tuple(violations))
        return EmpathyVerdict(status="pass")
    if not violations:
        return EmpathyVerdict(status="pass")
    return EmpathyVerdict(
        status="needs_rewrite",
        violations=tuple(violations),
        suggested_fix="把评判或诊断改成对用户感受的复述，点一下对方提到的人或事，并承认这件事对他有意义。",
    )


__all__ = ["GLOBAL_TABOO", "EmpathyVerdict", "EmpathyViolation", "check_empathy"]
