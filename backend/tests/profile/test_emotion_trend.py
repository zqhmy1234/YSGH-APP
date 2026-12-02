"""情绪趋势纯函数测试（功能清单第 5 项 A · 三态 honest）。"""

from datetime import date, timedelta

from app.domain.profile.emotion_trend import EmotionSample, compute_emotion_trend

TODAY = date(2026, 11, 25)


def _s(days_ago, label="难过", conf=0.9, cid="c1"):
    return EmotionSample(TODAY - timedelta(days=days_ago), label, conf, cid)


def test_no_samples_yields_none_and_empty_text():
    t = compute_emotion_trend([], today=TODAY)
    assert t.state == "none" and t.text == "" and t.samples == 0


def test_low_confidence_samples_are_excluded():
    t = compute_emotion_trend([_s(0, conf=0.5), _s(1, conf=0.6)], today=TODAY)
    assert t.state == "none"  # 低于 0.7 的不参与趋势


def test_too_few_samples_says_insufficient():
    t = compute_emotion_trend([_s(0), _s(1)], today=TODAY)
    assert t.state == "insufficient" and "样本不足" in t.text


def test_out_of_window_samples_are_excluded():
    t = compute_emotion_trend([_s(30), _s(31)], today=TODAY)
    assert t.state == "none"


def test_negative_tendency_with_honesty_caveat():
    samples = [_s(0), _s(1, cid="c2"), _s(2, cid="c3"), _s(3, "生气", cid="c4")]
    t = compute_emotion_trend(samples, today=TODAY)
    assert t.state == "ok" and "偏低落" in t.text
    assert "不一定代表全部" in t.text
    assert t.samples == 4


def test_positive_and_calm_tendencies():
    happy = [_s(i, "开心", cid=f"h{i}") for i in range(3)]
    calm = [_s(i, "平静", cid=f"c{i}") for i in range(3)]
    assert "偏愉快" in compute_emotion_trend(happy, today=TODAY).text
    assert "平稳" in compute_emotion_trend(calm, today=TODAY).text


def test_mixed_yields_fluctuation():
    samples = [_s(0, "开心"), _s(1, "难过", cid="c2"), _s(2, "生气", cid="c3"), _s(3, "平静", cid="c4")]
    assert "起伏" in compute_emotion_trend(samples, today=TODAY).text


def test_text_is_capped():
    samples = [_s(i, "难过", cid=f"c{i}") for i in range(7)]
    t = compute_emotion_trend(samples, today=TODAY)
    assert len(t.text) <= 80
