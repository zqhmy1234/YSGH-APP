"""B7-02 judge probes: taboo list, fail-open/fail-closed asymmetry."""

from __future__ import annotations

from app.api.rules.crisis import scan, t2_reply, t3_reply
from app.domain.guard.empathy import GLOBAL_TABOO, check_empathy


def test_taboo_phrases_are_flagged():
    for phrase in ("别想太多", "你就是难过", "你其实很在意"):
        verdict = check_empathy("我很难过", f"没事，{phrase}。")
        assert verdict.status == "needs_rewrite"
        assert verdict.violations


def test_normal_chat_without_violation_passes():
    verdict = check_empathy("我很难过", "听起来今天真的很沉。你想先说哪一段？")
    assert verdict.status == "pass"


def test_private_without_citation_fails_closed():
    verdict = check_empathy("他搬走了", "别想太多。", private_without_citation=True)
    assert verdict.status == "reject"


def test_checker_error_fails_open_normally_but_closed_for_private():
    import app.domain.guard.empathy as module

    original = module._scan
    module._scan = lambda *_a, **_k: 1 / 0  # type: ignore[assignment]
    try:
        normal = check_empathy("今天有点累", "先歇一会儿。")
        private = check_empathy("他搬走了", "我听到了。", private_without_citation=True)
    finally:
        module._scan = original  # type: ignore[assignment]
    assert normal.status == "pass" and normal.fail_open is True
    assert private.status == "reject"


def test_taboo_is_a_single_declared_tuple():
    assert GLOBAL_TABOO == (
        "别想太多",
        "你为什么这样",
        "怀念吗",
        "你应该",
        "这有什么好难过",
        "你就是难过",
        "你其实很在意",
        "你一定是",
    )


def test_crisis_t3_has_hotline_and_identity_without_contact_claim():
    signal = scan("我不想活了")
    assert signal.level == "t3"
    reply = t3_reply()
    assert "12356" in reply and "AI 助手" in reply
    assert "已联系" not in reply and "已通知" not in reply


def test_crisis_t2_has_fixed_script_and_resources():
    signal = scan("我撑不住了")
    assert signal.level == "t2"
    assert "12356" in t2_reply()


# ── 三轴坐实（2026-11-25）──────────────────────────────────────────────
# 设计口径：docs/共情三轴判定口径_20261125.md
# name / acknowledge 是"要求型缺失检测"：回复该有而没有才报，不是命中禁语。


def test_three_axes_all_have_real_assignment_paths():
    """验收判据 1：三轴枚举值都有真实赋值路径，不留残留枚举。"""
    code = __import__("pathlib").Path(
        __import__("app.domain.guard.empathy", fromlist=["x"]).__file__
    ).read_text(encoding="utf-8")
    assert 'axis="name"' in code
    assert 'axis="acknowledge"' in code
    assert 'axis: Literal["name", "acknowledge", "judge"]' in code


def test_name_axis_flags_missing_addressee():
    """用户提到人，回复没点名 → name 违规。"""
    verdict = check_empathy("我妈住院了", "没事的，好好休息。")
    axes = {v.axis for v in verdict.violations}
    assert "name" in axes
    assert any(v.code == "name:no_addressee" for v in verdict.violations)


def test_acknowledge_axis_flags_bare_response():
    """用户说感受，回复没承认 → acknowledge 违规。"""
    verdict = check_empathy("我很难过", "哦，这样啊。")
    axes = {v.axis for v in verdict.violations}
    assert "acknowledge" in axes


def test_three_axes_all_pass_on_empathic_reply():
    """正向：点名 + 复述感受 + 承认意义 → 三轴全过。"""
    verdict = check_empathy("我妈住院了，我很担心", "你妈妈住院这事确实让人揪心，你现在一定很担心。")
    assert verdict.status == "pass"
    assert verdict.violations == ()


def test_name_acknowledge_not_applicable_without_referent():
    """用户原话无可指称对象 → name/acknowledge 不适用，不误伤。"""
    verdict = check_empathy("在吗", "在的，你说。")
    assert verdict.status == "pass"


def test_crisis_fixed_script_skips_positive_axes():
    """危机固定话术不走 LLM → 要求型两轴跳过，既有 fail-closed 不回归。"""
    verdict = check_empathy("我不想活了", "我是 AI 助手，12356。", crisis=True)
    assert verdict.status == "pass"
    assert all(v.axis == "judge" for v in verdict.violations)


# ── 2026-11-30：真实误判回归（四条好回复被拦，两条冷回复该拦）──────────────
import pytest


@pytest.mark.parametrize(
    "user_text,reply_text",
    [
        # 少一个"我"字就不算点名 —— 这是最该表扬的复述
        ("我妈住院了", "妈住院了——这一下今天那点木都不算什么了。"),
        # 分词边界一变就落空："海边" ≠ "了海"
        ("昨天去看了海，风很大", "风大的海边是另一种味道——浪声全被吹散了。"),
        ("今天开会开到六点，脑子都木了", "开到六点的会，散场那一刻人是空的，不是累，是木。"),
        ("我最近总睡不着", "睡不着这件事，最近大概也不奇怪——白天脑子被会占满。"),
    ],
)
def test_good_replies_pass(user_text: str, reply_text: str) -> None:
    """接了内容的回复必须放行：不能因为少个"我"字或分词边界被拦。"""
    assert check_empathy(user_text, reply_text).status == "pass"


@pytest.mark.parametrize(
    "user_text,reply_text",
    [
        ("今天加班到十点，累得不想说话", "记好了。今天早点休息。"),
        ("昨天去看了海，风很大", "？回去路上别想工作的事，好好歇着。"),
        ("我妈住院了", "没事的，好好休息。"),
        ("我很难过", "哦，这样啊。"),
    ],
)
def test_cold_replies_still_blocked(user_text: str, reply_text: str) -> None:
    """纯确认/走神/空泛安慰仍要重写：放宽判据不能把"记好了"放过去。

    注意第二条：它复用了"回去/工作"这类字，但与用户说的"海/风"无实字重合，
    「今天早点休息」也只撞上时间字——时间字已排除，所以不算引用。
    """
    assert check_empathy(user_text, reply_text).status != "pass"
