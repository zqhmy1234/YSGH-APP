"""T01 零 DB 单测：六维取值域、弱默认、圈层标签、effective_state 派生与四个上限。

覆盖检验表逐行取自设计定稿 §四（11 行），D2 断言 closeness_band，D6 断言
derive_effective_state；所有断言可唯一定位到「关系 × 维度」。
"""

from __future__ import annotations

import pytest
from app.domain.person.relations_model import closeness_band, derive_effective_state, weak_default_closeness
from app.ports.person_relations import (
    EXCHANGE_AXES,
    ORIENTATIONS,
    UNEVALUATED,
    validate_closeness,
    validate_exchange,
    validate_origin,
    validate_phase_events,
    validate_phase_state,
    validate_side,
    validate_type_label,
)

# 设计定稿 §四覆盖性检验表 —— 逐行 (关系, origin, C, phase_state, phase_events, D2 标签, D6 派生态)
COVERAGE_ROWS = [
    ("我妈", "血缘", 1, {"state": "在世"}, [], "至近", "在世"),
    ("我老伴", "姻亲", 1, {"state": "已婚"}, [], "至近", "已婚"),
    ("我儿子", "血缘", 1, {"state": "在世"}, [], "至近", "在世"),
    ("我三舅", "血缘", 5, {"state": "在世"}, [{"type": "疏远↓"}], "一般", "在世但疏远"),
    ("我三舅姥爷", "血缘", 8, {"state": "在世"}, [], "很远", "在世但很远"),
    ("我表姐", "血缘", 6, {"state": "在世"}, [], "较疏", "在世"),
    ("我老乡", "地缘", 6, {"state": "相邻"}, [], "较疏", "相邻"),
    ("我儿班主任", "制度服务", 8, {"state": "在任"}, [], "很远", "在任"),
    ("我大学室友", "学缘", 3, {"state": "校友"}, [], "近", "校友"),
    ("挚友/发小", "趣缘", 1, {"state": "活跃"}, [], "至近", "至近"),
    ("点赞之交", "数字算法", 8, {"state": "潜水"}, [], "很远", "线上弱关系"),
]
assert len(COVERAGE_ROWS) == 11


@pytest.mark.parametrize(
    ("label", "origin", "closeness", "phase_state", "phase_events", "expected_band", "expected_state"),
    COVERAGE_ROWS,
    ids=[row[0] for row in COVERAGE_ROWS],
)
def test_coverage_table_row(label, origin, closeness, phase_state, phase_events, expected_band, expected_state):
    """定稿 §四每行：D2 圈层标签 + D6 派生态均唯一确定。"""
    assert closeness_band(closeness) == expected_band, f"{label} 的 D2"
    assert derive_effective_state(origin, phase_state, phase_events, closeness) == expected_state, f"{label} 的 D6"


def test_closeness_band_boundaries():
    assert closeness_band(0) == "至近"
    assert closeness_band(2) == "很近"
    assert closeness_band(5) == "一般"
    assert closeness_band(9) == "陌生"
    assert closeness_band(None) == UNEVALUATED
    assert closeness_band(10) == UNEVALUATED


def test_weak_default_closeness_matches_design_and_falls_back():
    assert weak_default_closeness("姻亲") == (4, 5)
    assert weak_default_closeness("血缘") == (2, 3)
    assert weak_default_closeness("制度服务") == (8, 8)
    assert weak_default_closeness("other_unknown") == (8, 8)
    assert weak_default_closeness("不存在") == (8, 8)


# --- 已拍板 #8：四个上限边界（超限 False，恰好等于上限 True） ---


def test_type_label_limit_10():
    assert validate_type_label(["标签"] * 10) is True
    assert validate_type_label(["标签"] * 11) is False


def test_note_chars_limit_200():
    assert validate_phase_events([{"type": "疏远↓", "note": "字" * 200}]) is True
    assert validate_phase_events([{"type": "疏远↓", "note": "字" * 201}]) is False


def test_phase_events_limit_50():
    assert validate_phase_events([{"type": "亲近↑"}] * 50) is True
    assert validate_phase_events([{"type": "亲近↑"}] * 51) is False


def test_orientations_are_pair_strings_only():
    assert ORIENTATIONS == ("顾人|顾己", "真情|功利", "自愿|被动", "谦让|争取", "救助|冷漠", "热情|冷淡")
    assert len(ORIENTATIONS) == 6


def test_orientations_limit_6():
    base = {axis: 0 for axis in EXCHANGE_AXES}
    base["optional"] = {"orientations": list(ORIENTATIONS)}
    assert validate_exchange(base) is True
    base["optional"] = {"orientations": [*ORIENTATIONS, ORIENTATIONS[0]]}
    assert validate_exchange(base) is False


# --- validate_phase_state：合法态由 origin 约束 ---


def test_phase_state_rejects_state_from_another_origin():
    assert validate_phase_state("血缘", "已婚") is False
    assert validate_phase_state("姻亲", "已婚") is True
    assert validate_phase_state("血缘", "在世") is True
    assert validate_phase_state("血缘", "") is False


def test_phase_state_unconstrained_origin_is_honest():
    assert validate_phase_state("拟制", "任意态") is True
    assert validate_phase_state("其他未知", "任意态") is True
    assert validate_phase_state("不存在的缘起", "在世") is False


# --- derive_effective_state 三例（架构 §1.3 / 定稿 §3.4） ---


def test_derive_married_but_distant():
    assert "疏远" in derive_effective_state("姻亲", {"state": "已婚"}, [{"type": "疏远↓"}], 7)


def test_derive_alive_but_broken():
    assert "断联" in derive_effective_state("血缘", {"state": "在世"}, [{"type": "断交"}], 9)


def test_derive_online_acquaintance_turned_close():
    assert "密友" in derive_effective_state("数字算法", {"state": "活跃"}, [{"type": "回暖↑"}], 3)


def test_derive_without_data_is_unevaluated():
    assert derive_effective_state("血缘", None, [], None) == UNEVALUATED
    assert derive_effective_state("血缘", {}, None, None) == UNEVALUATED


# --- 纯校验函数的取值域边界 ---


def test_exchange_axes_are_0_to_4():
    assert validate_exchange({axis: 0 for axis in EXCHANGE_AXES}) is True
    assert validate_exchange({axis: 4 for axis in EXCHANGE_AXES}) is True
    assert validate_exchange({**{axis: 0 for axis in EXCHANGE_AXES}, "affective": 5}) is False
    assert validate_exchange({"instrumental": 0}) is False
    assert validate_exchange(None) is True
    assert validate_exchange([]) is False


def test_exchange_optional_values():
    base = {axis: 2 for axis in EXCHANGE_AXES}
    assert validate_exchange({**base, "optional": {"return_homogeneity": "同质", "return_timing": "长期"}}) is True
    assert validate_exchange({**base, "optional": {"return_homogeneity": "乱填"}}) is False
    assert validate_exchange({**base, "optional": {"return_equity": 5}}) is False
    assert validate_exchange({**base, "optional": {"orientations": ["顾人|顾己", "热情|冷淡"]}}) is True
    assert validate_exchange({**base, "optional": {"orientations": ["顾人"]}}) is False  # 单极词不再接受
    assert validate_exchange({**base, "optional": {"orientations": ["不存在"]}}) is False


def test_closeness_domain():
    assert validate_closeness(0) is True
    assert validate_closeness(9) is True
    assert validate_closeness(-1) is False
    assert validate_closeness(10) is False
    assert validate_closeness(True) is False
    assert validate_closeness(None) is True


def test_origin_and_side_domain():
    assert validate_origin("血缘") is True
    assert validate_origin("数字算法") is True
    assert validate_origin("other_unknown") is True
    assert validate_origin("外星人") is False
    assert validate_side("外") is True
    assert validate_side("na") is True
    assert validate_side("旁听") is False


def test_phase_events_domain():
    assert validate_phase_events([{"type": "断交"}]) is True
    assert validate_phase_events([{"type": "不存在的事件"}]) is False
    assert validate_phase_events("断交") is False
    assert validate_phase_events([{"type": "和解", "delta": 2}]) is True
    assert validate_phase_events([{"type": "和解", "delta": True}]) is False
