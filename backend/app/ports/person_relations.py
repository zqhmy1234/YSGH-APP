"""六维人际关系元概念模型：取值域单一真源 + 纯 shape 校验（零 DB / 零 sqlalchemy）。

依据：
  - 设计定稿 §三（六维取值域）、§四（覆盖性检验 11 行）
  - 增量架构 §1.2（exchange JSON）、§1.3（phase_state/events + effective_state）、
    §7（共享知识单一真源）、§8 已拍板 #8（四个上限常量）

纪律：
  - 本文件只定义常量与纯函数，禁止 import sqlalchemy / app.db.* / app.services.*。
  - 存储与工具入参用中文标签值；仅两个内部默认码用英文：origin='other_unknown'、side='na'。
  - schema 的 Literal / sp 中文取值域 / sp 复述描述词 / 纯校验函数一律引用本文件，禁止别处硬编码。
"""

from __future__ import annotations

# ---------------------------------------------------------------------------
# D1 缘起 / D4 内外宗支 —— 有限枚举（另留内部默认码）
# ---------------------------------------------------------------------------

ORIGINS: tuple[str, ...] = (
    "血缘",
    "姻亲",
    "地缘",
    "业缘",
    "学缘",
    "趣缘",
    "拟制",
    "制度服务",
    "数字算法",
    "其他未知",
)
ORIGIN_DEFAULT: str = "other_unknown"  # 内部默认码，语义等同「其他未知」

SIDES: tuple[str, ...] = ("直系", "内", "外", "配偶方", "拟制内", "不适用")
SIDE_DEFAULT: str = "na"  # 内部默认码，语义等同「不适用」

# D3 同辈排行：存用户原话标签，此处仅建议词表（非严格枚举，故不设 validate_rank）。
RANKS: tuple[str, ...] = ("伯", "仲", "叔", "季", "大", "二", "三", "四", "小", "老大", "老二", "老三")

# ---------------------------------------------------------------------------
# D5 交往法则 —— 4 必填主轴 + 选填回报法则 + 取向词
# ---------------------------------------------------------------------------

EXCHANGE_AXES: tuple[str, ...] = ("instrumental", "affective", "obligation", "actual")
EXCHANGE_AXIS_MIN: int = 0
EXCHANGE_AXIS_MAX: int = 4

RETURN_HOMOGENEITY: tuple[str, ...] = ("同质", "混合", "异质")
RETURN_TIMING: tuple[str, ...] = ("即时", "延后", "长期")
RETURN_EQUITY_MIN: int = 0
RETURN_EQUITY_MAX: int = 4

# 石秀印(1993)十极维度在本期收敛为 6 对取向词；入参/校验/JSON 存储统一用整对串，
# 避免 wire 层出现「单极词 vs 整对串」两形态分叉（team-lead 对 T01 #6 的裁决）。
ORIENTATION_PAIRS: tuple[tuple[str, str], ...] = (
    ("顾人", "顾己"),
    ("真情", "功利"),
    ("自愿", "被动"),
    ("谦让", "争取"),
    ("救助", "冷漠"),
    ("热情", "冷淡"),
)
# 取向词取值域单一形态：6 个整对串（与架构 §1.2 JSON 示例、定稿 §3.3 六对一致）。
ORIENTATIONS: tuple[str, ...] = tuple(f"{left}|{right}" for left, right in ORIENTATION_PAIRS)
_ORIENTATION_VALUES: frozenset[str] = frozenset(ORIENTATIONS)
# 单极词仅供 sp 取值域文档展示，不进校验、不入参、不落 JSON。
ORIENTATION_TERMS: tuple[str, ...] = tuple(word for pair in ORIENTATION_PAIRS for word in pair)

# ---------------------------------------------------------------------------
# D2 差序圈层 —— C 0..9（越小越近），band 由 C 派生不落库
# ---------------------------------------------------------------------------

CLOSENESS_MIN: int = 0
CLOSENESS_MAX: int = 9
# 索引即 C：0/1 同为「至近」（C1=我妈/挚友），C8=很远（三舅姥爷/点赞之交），C9=陌生。
CLOSENESS_BANDS: tuple[str, ...] = (
    "至近",  # C0 自我/最内圈
    "至近",  # C1
    "很近",  # C2
    "近",    # C3
    "较近",  # C4
    "一般",  # C5
    "较疏",  # C6
    "疏",    # C7
    "很远",  # C8
    "陌生",  # C9
)

# 弱默认只作复述起点、不写列（已拍板 #4）。origin -> (lo, hi)。
# 判断说明：血缘设计给三段（直系 C1-2 / 近旁系 C2-3 / 远旁系 C5-6），origin 单键取近旁系代表；
# 数字算法设计未列显式弱默认，按「拿不准取较疏」取 6-8（点赞之交落 C8）；其他未知诚实兜底取较疏。
CLOSENESS_WEAK_DEFAULT: dict[str, tuple[int, int]] = {
    "血缘": (2, 3),
    "姻亲": (4, 5),
    "地缘": (6, 6),
    "业缘": (5, 5),
    "学缘": (5, 5),
    "趣缘": (5, 6),
    "拟制": (3, 4),
    "制度服务": (8, 8),
    "数字算法": (6, 8),
    "其他未知": (8, 8),
    ORIGIN_DEFAULT: (8, 8),
}
CLOSENESS_WEAK_FALLBACK: tuple[int, int] = (8, 8)  # 未知 origin 的诚实兜底

# ---------------------------------------------------------------------------
# D6 时态 —— 缘起驱动状态机（合法态由 origin 约束，非全局枚举）+ 强度事件流
# ---------------------------------------------------------------------------

PHASE_EVENTS: tuple[str, ...] = ("亲近↑", "疏远↓", "断交", "回暖", "重新联系", "冲突", "和解")

# 设计定稿 §3.4 状态机表；趣缘/数字共用一套，姻亲含伴侣态。
# 拟制 / 其他未知 / other_unknown 无定义状态机：validate_phase_state 不约束（诚实兜底）。
PHASE_MACHINE: dict[str, tuple[str, ...]] = {
    "血缘": ("在世", "离世"),
    "姻亲": ("恋爱", "订婚", "已婚", "离异", "丧偶", "再婚"),
    "业缘": ("在职", "离职", "前同事"),
    "学缘": ("在读", "毕业", "校友"),
    "地缘": ("相邻", "搬离", "同乡", "迁居"),
    "趣缘": ("活跃", "潜水", "退出群", "取关"),
    "数字算法": ("活跃", "潜水", "退出群", "取关"),
    "制度服务": ("在任", "卸任", "服务结束"),
}

BREAK_EVENT: str = "断交"
DISTANT_EVENT: str = "疏远↓"
# 架构 §1.3 写「回暖↑」，设计 §3.4 事件枚举写「回暖」（无箭头）；两者都视作回暖。
WARM_EVENTS: frozenset[str] = frozenset({"回暖", "回暖↑"})

# 派生触发阈值。前两项来自架构 §1.3；后三项来自定稿 §四覆盖检验表（三舅姥爷 C8 /
# 点赞之交 C8 / 挚友 C1）——两者冲突时以「逐行断言的覆盖表」为准，见交付说明。
WARM_CLOSE_MAX: int = 3          # 回暖 且 C<=3 → 转密友
VERY_FAR_MIN: int = 8            # C>=8 且有当前态 → …但很远
ONLINE_WEAK_MIN: int = 7         # 数字算法 且 C>=7 → 线上弱关系
VERY_CLOSE_MAX: int = 1          # 学缘/趣缘 且 C<=1 → 至近（覆盖表「挚友/发小」行）
CLOSE_BAND_OVERRIDE_ORIGINS: frozenset[str] = frozenset({"学缘", "趣缘"})
# 「但很远」只对血亲差序有意义：覆盖表「三舅姥爷」C8→在世但很远，而「班主任」制度服务
# C8 仍为「在任」（角色态不被亲疏改写），故按 origin 限定。
FAR_BAND_OVERRIDE_ORIGINS: frozenset[str] = frozenset({"血缘"})
DIGITAL_ORIGINS: frozenset[str] = frozenset({"数字算法"})

# ---------------------------------------------------------------------------
# sp 复述用的派生态描述词（单一真源；derive_effective_state 输出逐词取自此处）
# ---------------------------------------------------------------------------

UNEVALUATED: str = "未评估"
EFFECTIVE_STATE_DESCRIPTORS: dict[str, str] = {
    "connector": "但",
    "broken": "已断联",
    "distant": "疏远",
    "very_far": "很远",
    "warm": "转密友",
    "online_weak": "线上弱关系",
    "unevaluated": UNEVALUATED,
}

# ---------------------------------------------------------------------------
# 已拍板 #8：四个上限常量（全局单一真源，超限 validate 返回 False → 422）
# ---------------------------------------------------------------------------

MAX_TYPE_LABEL: int = 10
MAX_ORIENTATIONS: int = 6
MAX_PHASE_EVENTS: int = 50
MAX_NOTE_CHARS: int = 200

# ---------------------------------------------------------------------------
# 纯校验函数（入参统一用 object 再 isinstance 收窄；None 一律表示「未记录」，合法）
# ---------------------------------------------------------------------------


def validate_origin(value: object) -> bool:
    """合法 origin：10 个中文标签或内部默认码 other_unknown。"""
    return isinstance(value, str) and (value in ORIGINS or value == ORIGIN_DEFAULT)


def validate_side(value: object) -> bool:
    """合法 side：6 个中文标签或内部默认码 na。"""
    return isinstance(value, str) and (value in SIDES or value == SIDE_DEFAULT)


def validate_closeness(value: object) -> bool:
    """C ∈ [0,9]；None 表示未评估（合法）；bool 不算整数。"""
    if value is None:
        return True
    return (
        isinstance(value, int)
        and not isinstance(value, bool)
        and CLOSENESS_MIN <= value <= CLOSENESS_MAX
    )


def validate_type_label(value: object) -> bool:
    """开放多选标签：最长 MAX_TYPE_LABEL，元素为非空字符串。"""
    if value is None:
        return True
    if not isinstance(value, list) or len(value) > MAX_TYPE_LABEL:
        return False
    return all(isinstance(item, str) and bool(item.strip()) for item in value)


def _valid_score(value: object, low: int, high: int) -> bool:
    """0..4 / 0..4 刻度共用的整数判定（bool 不算整数）。"""
    return (
        isinstance(value, int)
        and not isinstance(value, bool)
        and low <= value <= high
    )


def validate_exchange(value: object) -> bool:
    """D5 exchange：4 必填轴各 0..4；optional 子对象值合法且取向词不超上限。"""
    if value is None:  # NULL = 未记录
        return True
    if not isinstance(value, dict):
        return False
    for axis in EXCHANGE_AXES:
        if not _valid_score(value.get(axis), EXCHANGE_AXIS_MIN, EXCHANGE_AXIS_MAX):
            return False
    optional = value.get("optional")
    if optional is None:
        return True
    if not isinstance(optional, dict):
        return False
    if "return_homogeneity" in optional:
        if optional["return_homogeneity"] not in RETURN_HOMOGENEITY:
            return False
    if "return_timing" in optional:
        if optional["return_timing"] not in RETURN_TIMING:
            return False
    if "return_equity" in optional:
        if not _valid_score(optional["return_equity"], RETURN_EQUITY_MIN, RETURN_EQUITY_MAX):
            return False
    if "orientations" in optional:
        orientations = optional["orientations"]
        if not isinstance(orientations, list) or len(orientations) > MAX_ORIENTATIONS:
            return False
        if any(item not in _ORIENTATION_VALUES for item in orientations):
            return False
    return True


def validate_phase_state(origin: object, state: object) -> bool:
    """D6 当前态：非空字符串且须在该 origin 的状态机合法态内。

    拟制 / 其他未知 / other_unknown 无定义状态机 → 任意非空态合法（不编造合法集）。
    """
    if not validate_origin(origin):
        return False
    if state is None:  # NULL = 未记录
        return True
    if not isinstance(state, str) or not state.strip():
        return False
    allowed = PHASE_MACHINE.get(origin)
    if allowed is None:
        return True
    return state in allowed


def validate_phase_events(value: object) -> bool:
    """D6 强度事件数组：7 值事件、条数与 note 长度均不超上限。"""
    if value is None:  # 容忍缺省（写路径默认 '[]'）
        return True
    if not isinstance(value, list) or len(value) > MAX_PHASE_EVENTS:
        return False
    for event in value:
        if not isinstance(event, dict) or event.get("type") not in PHASE_EVENTS:
            return False
        note = event.get("note")
        if note is not None:
            if not isinstance(note, str) or len(note) > MAX_NOTE_CHARS:
                return False
        delta = event.get("delta")
        if delta is not None and not (
            isinstance(delta, int) and not isinstance(delta, bool)
        ):
            return False
    return True


__all__ = [
    "BREAK_EVENT",
    "CLOSENESS_BANDS",
    "CLOSENESS_MAX",
    "CLOSENESS_MIN",
    "CLOSENESS_WEAK_DEFAULT",
    "CLOSENESS_WEAK_FALLBACK",
    "CLOSE_BAND_OVERRIDE_ORIGINS",
    "DIGITAL_ORIGINS",
    "DISTANT_EVENT",
    "EFFECTIVE_STATE_DESCRIPTORS",
    "EXCHANGE_AXES",
    "EXCHANGE_AXIS_MAX",
    "EXCHANGE_AXIS_MIN",
    "FAR_BAND_OVERRIDE_ORIGINS",
    "MAX_NOTE_CHARS",
    "MAX_ORIENTATIONS",
    "MAX_PHASE_EVENTS",
    "MAX_TYPE_LABEL",
    "ONLINE_WEAK_MIN",
    "ORIGIN_DEFAULT",
    "ORIGINS",
    "ORIENTATIONS",
    "ORIENTATION_PAIRS",
    "PHASE_EVENTS",
    "PHASE_MACHINE",
    "RANKS",
    "RETURN_EQUITY_MAX",
    "RETURN_EQUITY_MIN",
    "RETURN_HOMOGENEITY",
    "RETURN_TIMING",
    "SIDES",
    "SIDE_DEFAULT",
    "UNEVALUATED",
    "VERY_CLOSE_MAX",
    "VERY_FAR_MIN",
    "WARM_CLOSE_MAX",
    "WARM_EVENTS",
    "validate_closeness",
    "validate_exchange",
    "validate_type_label",
    "validate_origin",
    "validate_phase_events",
    "validate_phase_state",
    "validate_side",
]
