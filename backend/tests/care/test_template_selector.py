"""文案挑选纯函数：设计稿 §五 六组实测结果 + 关键负向。

只读 docs/copy_library/template_pool.json，本测试负责读入（纯函数本身零 IO）。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from app.domain.care import template_selector
from app.domain.care.template_selector import FORBIDDEN_TOPICS, select_templates

_POOL_PATH = Path(__file__).resolve().parents[3] / "docs/copy_library/template_pool.json"


@pytest.fixture(scope="module")
def pool() -> list[dict]:
    return list(json.loads(_POOL_PATH.read_text(encoding="utf-8"))["pool"])


def _pick(pool, *, seq: int, label: str, streak: int, hour: int) -> list[str]:
    return select_templates(
        pool,
        rotation_seq=seq,
        detected_label=label,
        streak_days=streak,
        local_hour=hour,
    )


def _template_of(pool, entry_id: str) -> str:
    """按 pool 的 id 取模板原文——纯函数返回句子而非 id，用原文反证选中了哪条。"""
    return str(next(entry["template"] for entry in pool if entry["id"] == entry_id))


def test_sad_day1_daytime_picks_ask_sad_day1(pool):
    assert _pick(pool, seq=1, label="sad", streak=1, hour=10)[0] == _template_of(pool, "ask_sad_day1")


def test_sad_day1_latenight_picks_latenight_soft(pool):
    assert _pick(pool, seq=1, label="sad", streak=1, hour=23)[0] == _template_of(pool, "ask_latenight_soft")


def test_sad_day2_picks_day2_check(pool):
    # best 组两条（ask_day2_check / ask_day2_open，按 id 排序），seq=2 → index 0。
    assert _pick(pool, seq=2, label="sad", streak=2, hour=12)[0] == _template_of(pool, "ask_day2_check")


def test_sad_day3_picks_companion_day3(pool):
    assert _pick(pool, seq=1, label="sad", streak=3, hour=12)[0] == _template_of(pool, "companion_day3")


def test_angry_daytime_picks_angry_companion(pool):
    first = _pick(pool, seq=1, label="angry", streak=1, hour=12)[0]
    assert first in {
        _template_of(pool, entry_id)
        for entry_id in ("companion_angry", "companion_angry_vent", "companion_angry_space")
    }


def test_angry_latenight_picks_companion_latenight(pool):
    # best 组两条（companion_latenight / companion_latenight_nopressure），seq=2 → index 0。
    assert _pick(pool, seq=2, label="angry", streak=1, hour=23)[0] == _template_of(
        pool, "companion_latenight"
    )


def test_angry_never_picks_echo_ask_templates(pool):
    echo_templates = {
        str(entry["template"])
        for entry in pool
        if str(entry.get("id") or "").startswith("ask_echo_")
    }
    for seq in (1, 2, 3, 4, 5):
        sentences = _pick(pool, seq=seq, label="angry", streak=1, hour=12)
        assert sentences, "生气档必须有可用陪伴句"
        assert not (set(sentences) & echo_templates), "回响追问不得串进关怀"


def test_daytime_never_picks_time_range_entries(pool):
    night_sentences = {
        text
        for entry in pool
        if (entry.get("conditions") or {}).get("time_range")
        for text in [str(entry.get("template") or ""), *(entry.get("variants") or [])]
    }
    for label in ("sad", "angry"):
        for hour in (5, 8, 12, 21):
            sentences = _pick(pool, seq=1, label=label, streak=1, hour=hour)
            assert not (set(sentences) & night_sentences), "非深夜不得挑深夜措辞"


def test_rotation_seq_actually_rotates_within_same_specificity(pool):
    picks = [_pick(pool, seq=seq, label="angry", streak=1, hour=12)[0] for seq in (1, 2, 3)]
    assert len(set(picks)) == 3, f"同级三条应真轮换，实际 {picks}"


def test_forbidden_topics_are_filtered_sentence_by_sentence(pool, monkeypatch):
    assert len(FORBIDDEN_TOPICS) == 10
    monkeypatch.setattr(template_selector, "FORBIDDEN_TOPICS", (*FORBIDDEN_TOPICS, "怎么啦"))
    # ask_sad_day1 的 template 含「今天怎么啦」→ 该条整条被剔，落到次具体的 sad 条目。
    first = _pick(pool, seq=1, label="sad", streak=1, hour=10)[0]
    assert first != _template_of(pool, "ask_sad_day1")
    assert all("怎么啦" not in sentence for sentence in _pick(pool, seq=1, label="sad", streak=1, hour=10))


def test_unknown_label_falls_back_to_other(pool):
    assert _pick(pool, seq=1, label="fear", streak=1, hour=12)[0] == _template_of(pool, "companion_other")
