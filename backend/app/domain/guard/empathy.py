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
    # 话题关键词：用户原话里 2-4 字片段在回复中复现（排除停用词）
    for seg in re.findall(r"[\u4e00-\u9fff]{2,4}", user_text or ""):
        if seg in _NAME_STOPWORDS or seg not in reply_text:
            continue
        return True
    return False


def _ack_applicable(user_text: str) -> bool:
    """acknowledge 轴适用性：用户原话有情绪词或足够事件内容才适用。

    纯问候/纯指令（"在吗""记一下"）没有需要被承认的感受或事件，
    不进入本轴判定，避免把正常寒暄误报成共情缺失。
    """
    if any(w in user_text for w in _EMOTION_WORDS):
        return True
    # 事件内容：>=6 个汉字视为有可引用的经历片段
    return len(re.findall(r"[\u4e00-\u9fff]", user_text or "")) >= 6


def _has_acknowledgement(user_text: str, reply_text: str) -> bool:
    """acknowledge 轴：感受复述 / 意义承认 / 经历引用，任一命中即通过。"""
    if any(w in user_text and w in reply_text for w in _EMOTION_WORDS):
        return True
    if any(p in reply_text for p in _ACK_PHRASES):
        return True
    core = (user_text or "")[:12]
    return any(seg in reply_text for seg in re.findall(r"[\u4e00-\u9fff]{2,4}", core) if seg not in _NAME_STOPWORDS)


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
        if not (crisis or minor):
            if (user_text or "").strip() and (reply_text or "").strip():
                if not _has_addressee(user_text, reply_text):
                    violations.append(EmpathyViolation(
                        code="name:no_addressee", quote=reply_text[:40], axis="name",
                    ))
                if _ack_applicable(user_text) and not _has_acknowledgement(user_text, reply_text):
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
