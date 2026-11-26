"""情绪信号记录的**纯判据**（第 6 项 v6 §六「防误报」）。

零 DB / 零 IO / 零 services 依赖：只按传入的情绪标签与 ASR 结果判"记不记"。

为什么低置信**照记**：用户明确取消 0.7 门槛（v6 §六「低置信只在记录，不作触发
门槛，不再设 0.4」）。本函数刻意不读 confidence —— 把低置信信号也落库，由后续
规则层决定发不发；这里若再加任何阈值，等于偷偷恢复被取消的门槛。

防误报三道（全部来自 ASR 当轮的 AsrResult，落库后无法追补）：
  1. not_oral=True —— 非口语（朗读/噪音），不是用户真实情绪；
  2. emotion_source 含 laughter / audio_event —— 笑声被声学模型误判成情绪；
  3. emotion_bonus=True —— 音频事件给情绪的加成，不是独立证据。
"""
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    # 仅类型标注用；AsrResult 是标准库 dataclass，运行时无需依赖 infra。
    from app.infra.asr.models import AsrResult

# 归一到 pool.json 的 conditions.emotion 取值域：sad / angry / other / calm。
_CALM_LABELS = frozenset({"", "平静", "calm", "neutral", "none", "null"})
_LABEL_MAP = {
    "难过": "sad",
    "sad": "sad",
    "生气": "angry",
    "angry": "angry",
}
_FALLBACK_LABEL = "other"
_CALM_LABEL = "calm"


def normalize_label(emotion: str | None) -> str:
    """把 ASR/内容的情绪标签归一为 pool 使用的四值域。

    Args:
        emotion: 情绪标签（可能是中文「难过」「生气」、英文或 None）。

    Returns:
        `"sad"` / `"angry"` / `"other"` / `"calm"`。未识别的负面标签一律
        `"other"`（保守陪伴档），平静与缺失一律 `"calm"`（不记录）。
    """
    text = str(emotion or "").strip().lower()
    if text in _CALM_LABELS:
        return _CALM_LABEL
    return _LABEL_MAP.get(text, _FALLBACK_LABEL)


def should_record(emotion: str | None, asr_result: AsrResult) -> bool:
    """这一条 ASR 结果是否值得落成一条情绪信号。

    Args:
        emotion: 内容上的情绪标签（归一后为 calm 则不记）。
        asr_result: ASR 当轮结果；防误报字段必须来自当轮，不能用落库后的快照猜测。

    Returns:
        True = 允许落库；False = 平静/未测得或三道防误报任一命中。
        低置信度不在此判据内（用户取消门槛），仍返回 True。
    """
    if normalize_label(emotion) == _CALM_LABEL:
        return False
    if bool(asr_result.not_oral):
        return False
    source = str(asr_result.emotion_source or "").lower()
    if "laughter" in source or "audio_event" in source:
        return False
    if bool(asr_result.emotion_bonus):
        return False
    return True


__all__ = ["normalize_label", "should_record"]
