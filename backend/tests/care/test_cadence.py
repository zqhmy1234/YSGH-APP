"""第 6 项 §六「发不发」纯规则全分支（零 DB / 零 IO / 零 LLM）。"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from app.domain.care.cadence import LOCAL_TZ, CareHistory, decide_dispatch

# 2026-11-27 04:00Z = +08:00 12:00（白天）
NOON = datetime(2026, 11, 27, 4, 0, tzinfo=UTC)
LATE = datetime(2026, 11, 27, 15, 0, tzinfo=UTC)   # +08:00 23:00
EARLY = datetime(2026, 11, 26, 23, 30, tzinfo=UTC)  # +08:00 07:30


def _signals(*levels: str) -> list:
    return [
        SimpleNamespace(id=f"s-{i}", crisis_level=level, detected_label="sad")
        for i, level in enumerate(levels, start=1)
    ]


def test_no_signal_skips():
    d = decide_dispatch([], local_now=NOON, sent_last_3d=CareHistory(), last_care_at=None)
    assert d.action == "skip" and d.reason == "no_signal"


def test_quiet_hours_22_to_08_skip():
    for now in (LATE, EARLY):
        d = decide_dispatch(
            _signals("none"), local_now=now, sent_last_3d=CareHistory(), last_care_at=None
        )
        assert d.action == "skip" and d.reason == "quiet_hours"
    assert LATE.astimezone(LOCAL_TZ).hour == 23
    assert EARLY.astimezone(LOCAL_TZ).hour == 7


def test_daily_cap_skips_even_in_daytime():
    d = decide_dispatch(
        _signals("none"),
        local_now=NOON,
        sent_last_3d=CareHistory(sent_today=1, sent_last_3d=1),
        last_care_at=None,
    )
    assert d.action == "skip" and d.reason == "daily_cap"


def test_cadence_tiers_decay_by_sent_last_3d():
    expected = ((0, "normal"), (1, "light"), (2, "companion"), (5, "companion"))
    for sent, tier in expected:
        d = decide_dispatch(
            _signals("none"),
            local_now=NOON,
            sent_last_3d=CareHistory(sent_last_3d=sent),
            last_care_at=None,
        )
        assert d.action == "send"
        assert d.cadence_tier == tier


def test_t1_is_not_a_crisis_bypass():
    d = decide_dispatch(
        _signals("t1"), local_now=NOON, sent_last_3d=CareHistory(), last_care_at=None
    )
    assert d.action == "send"
    assert d.crisis_level is None  # t1 走正规链路，靠 payload 让 check_empathy(crisis=True) 生效


def test_t2_t3_bypass_every_other_rule():
    for level in ("t2", "t3"):
        # 深夜 + 当天已发也应旁路：固定话术 0 LLM。
        d = decide_dispatch(
            _signals("none", level),
            local_now=LATE,
            sent_last_3d=CareHistory(sent_today=1, sent_last_3d=2),
            last_care_at=None,
        )
        assert d.action == "bypass_crisis"
        assert d.crisis_level == level
        assert d.reason == f"crisis_bypass:{level}"
        assert len(d.signal_ids) == 2


def test_fallback_requires_failed_twice_and_cooldown():
    failed = CareHistory(failed_last_3d=2)
    ready = decide_dispatch(
        _signals("none"), local_now=NOON, sent_last_3d=failed, last_care_at=None
    )
    assert ready.action == "fallback" and ready.cadence_tier == "companion"

    old = NOON - timedelta(days=3)
    assert decide_dispatch(
        _signals("none"), local_now=NOON, sent_last_3d=failed, last_care_at=old
    ).action == "fallback"

    fresh = NOON - timedelta(days=1)
    d = decide_dispatch(
        _signals("none"), local_now=NOON, sent_last_3d=failed, last_care_at=fresh
    )
    assert d.action == "send" and d.reason.startswith("cadence:")

    only_one_failure = decide_dispatch(
        _signals("none"),
        local_now=NOON,
        sent_last_3d=CareHistory(failed_last_3d=1),
        last_care_at=None,
    )
    assert only_one_failure.action == "send"


def test_awareness_of_timezone_conversion():
    """显式校验 +08 边界：22:00 静默、08:00 不静默。"""
    at_22 = datetime(2026, 11, 27, 14, 0, tzinfo=UTC)
    at_08 = datetime(2026, 11, 27, 0, 0, tzinfo=UTC)
    assert at_22.astimezone(LOCAL_TZ).hour == 22
    assert at_08.astimezone(LOCAL_TZ).hour == 8
    assert decide_dispatch(
        _signals("none"), local_now=at_22, sent_last_3d=CareHistory(), last_care_at=None
    ).reason == "quiet_hours"
    assert decide_dispatch(
        _signals("none"), local_now=at_08, sent_last_3d=CareHistory(), last_care_at=None
    ).action == "send"


def test_naive_datetime_is_not_accepted_silently():
    """tz-naive 时间在 +08 换算时会按系统本地时区猜——显式拒绝（fail-closed）。"""
    import pytest

    naive = datetime(2026, 11, 27, 12, 0)  # noqa: DTZ001 —— 故意构造 tz-naive 输入
    with pytest.raises(ValueError):
        decide_dispatch(
            _signals("none"), local_now=naive, sent_last_3d=CareHistory(), last_care_at=None
        )
