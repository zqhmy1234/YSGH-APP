"""情绪信号防误报判据（纯函数，零 DB）。

钉住 v6 §六「取消 0.7 门槛、防误报三道」：低置信照记，但 not_oral /
笑声来源 / emotion_bonus 命中一律不记。
"""
from __future__ import annotations

from app.domain.care.signal import normalize_label, should_record
from app.infra.asr.models import AsrResult


def _asr(**kwargs) -> AsrResult:
    return AsrResult(text="今天有点累", channel="primary", **kwargs)


def test_calm_and_missing_emotion_are_not_recorded():
    assert should_record("平静", _asr()) is False
    assert should_record(None, _asr(emotion_confidence=0.99)) is False
    assert should_record("", _asr()) is False


def test_not_oral_is_not_recorded():
    assert should_record("难过", _asr(not_oral=True, emotion_confidence=0.9)) is False
    assert should_record("难过", _asr(not_oral=False, emotion_confidence=0.9)) is True


def test_laughter_source_is_not_recorded():
    # 声学事件把笑声误判成情绪（design 实测坑）：两种来源写法都要挡。
    assert should_record("难过", _asr(emotion_source="audio_event_laughter")) is False
    assert should_record("开心", _asr(emotion_source="laughter")) is False
    assert should_record("难过", _asr(emotion_source="sensevoice_local")) is True


def test_emotion_bonus_is_not_recorded():
    assert should_record("难过", _asr(emotion_bonus=True)) is False
    assert should_record("难过", _asr(emotion_bonus=False)) is True


def test_low_confidence_is_still_recorded():
    """用户取消 0.7 门槛后，低置信只在记录，不在这里再设新阈值。"""
    for confidence in (0.0, 0.1, 0.4, 0.69, 0.9):
        assert should_record("难过", _asr(emotion_confidence=confidence)) is True


def test_normalize_label_maps_to_pool_vocabulary():
    assert normalize_label("难过") == "sad"
    assert normalize_label("sad") == "sad"
    assert normalize_label("生气") == "angry"
    assert normalize_label("恐惧") == "other"
    assert normalize_label("平静") == "calm"
    assert normalize_label(None) == "calm"
