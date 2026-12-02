"""六维人际关系的纯派生规则（零 DB、零 IO、可单测）。

所有合法取值与描述词均引用 app.ports.person_relations 单一真源；本模块只做派生，
不读库、不写库、不 import 任何服务层。派生规则来自：
  - 增量架构 §1.3：断交 → …但已断联；疏远↓ → …但疏远；回暖 且 C<=3 → …转密友；否则回退当前态
  - 设计定稿 §四覆盖检验表：三舅姥爷 C8 → 在世但很远；挚友 C1 → 至近；
    点赞之交（数字算法/潜水/C8）→ 线上弱关系
无数据时返回 ports 的「未评估」，不编造状态。
"""

from __future__ import annotations

from app.ports.person_relations import (
    BREAK_EVENT,
    CLOSE_BAND_OVERRIDE_ORIGINS,
    CLOSENESS_BANDS,
    CLOSENESS_WEAK_DEFAULT,
    CLOSENESS_WEAK_FALLBACK,
    DIGITAL_ORIGINS,
    DISTANT_EVENT,
    EFFECTIVE_STATE_DESCRIPTORS,
    FAR_BAND_OVERRIDE_ORIGINS,
    ONLINE_WEAK_MIN,
    VERY_CLOSE_MAX,
    VERY_FAR_MIN,
    WARM_CLOSE_MAX,
    WARM_EVENTS,
    validate_closeness,
)


def closeness_band(value: int | None) -> str:
    """由 C（0..9）派生纯亲疏形容词；非法/未评估输入返回 ports 的「未评估」。"""
    if value is None or not validate_closeness(value):
        return EFFECTIVE_STATE_DESCRIPTORS["unevaluated"]
    return CLOSENESS_BANDS[value]


def weak_default_closeness(origin: str) -> tuple[int, int]:
    """取 origin 的弱默认 (lo, hi)，仅作复述起点；未知 origin 诚实兜底取较疏一档。"""
    return CLOSENESS_WEAK_DEFAULT.get(origin, CLOSENESS_WEAK_FALLBACK)


def _current_state(phase_state: dict | None) -> str:
    """从 phase_state 取当前态标签；结构非法/缺态时返回空串（不编造）。"""
    if not isinstance(phase_state, dict):
        return ""
    state = phase_state.get("state")
    if not isinstance(state, str) or not state.strip():
        return ""
    return state.strip()


def _event_types(phase_events: list | None) -> list[str]:
    """抽取事件类型；兼容 dict 元素（正式 schema）与裸字符串（容错）。"""
    types: list[str] = []
    if not isinstance(phase_events, list):
        return types
    for event in phase_events:
        if isinstance(event, dict):
            event_type = event.get("type")
            if isinstance(event_type, str):
                types.append(event_type)
        elif isinstance(event, str):
            types.append(event)
    return types


def _with_state(state: str, suffix: str) -> str:
    """拼「当前态但后缀」；无当前态时只回后缀。连接词取自 ports 单一真源。"""
    if not state:
        return suffix
    return f"{state}{EFFECTIVE_STATE_DESCRIPTORS['connector']}{suffix}"


def derive_effective_state(
    origin: str,
    phase_state: dict | None,
    phase_events: list | None,
    closeness: int | None,
) -> str:
    """按「事件优先 → 圈层兜底 → 当前态 → 未评估」派生 effective_state。

    优先级（自上而下短路）：
      1. 断交事件            → 「{当前态}但已断联」
      2. 疏远↓ 事件          → 「{当前态}但疏远」
      3. 回暖 且 C<=3        → 「{当前态}转密友」
      4. 数字算法 且 C>=7    → 「线上弱关系」（覆盖表「点赞之交」）
      5. 血缘 且 C>=8 且有态 → 「{当前态}但很远」（覆盖表「三舅姥爷」，不误伤「班主任」）
      6. 学缘/趣缘 且 C<=1   → 圈层标签「至近」（覆盖表「挚友/发小」）
      7. 有当前态            → 当前态标签（覆盖表多数行）
      8. 仅 C                → 圈层标签
      9. 全无数据            → 「未评估」

    说明：架构 §1.3 写「疏远↓且 C>=7」，定稿 §四「三舅」行是 C5+疏远↓→在世但疏远；
    逐行断言的覆盖表优先，故疏远↓事件单独即可触发（不额外设 C 下限）。
    """
    state = _current_state(phase_state)
    types = _event_types(phase_events)
    c = closeness if validate_closeness(closeness) and closeness is not None else None
    descriptors = EFFECTIVE_STATE_DESCRIPTORS

    if BREAK_EVENT in types:
        return _with_state(state, descriptors["broken"])
    if DISTANT_EVENT in types:
        return _with_state(state, descriptors["distant"])
    if any(item in WARM_EVENTS for item in types) and c is not None and c <= WARM_CLOSE_MAX:
        suffix = descriptors["warm"]
        return f"{state}{suffix}" if state else suffix
    if origin in DIGITAL_ORIGINS and c is not None and c >= ONLINE_WEAK_MIN:
        return descriptors["online_weak"]
    if origin in FAR_BAND_OVERRIDE_ORIGINS and c is not None and c >= VERY_FAR_MIN and state:
        return _with_state(state, descriptors["very_far"])
    if c is not None and c <= VERY_CLOSE_MAX and origin in CLOSE_BAND_OVERRIDE_ORIGINS:
        return closeness_band(c)
    if state:
        return state
    if c is not None:
        return closeness_band(c)
    return descriptors["unevaluated"]


__all__ = ["closeness_band", "derive_effective_state", "weak_default_closeness"]
