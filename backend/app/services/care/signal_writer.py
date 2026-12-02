"""情绪信号写入编排（第 6 项 v6 §三 ②→③）。

职责边界：
  · 判定"记不记" → `app.domain.care.signal.should_record`（纯函数）；
  · 危机等级判定 → `app.api.rules.crisis.scan`（当场判定，落库供 T1 fail-closed 复用）；
  · 本模块只做取数、算用户内序号、落库、幂等冲突处理。

为什么防误报字段从 `content.extra.audio_processing` 取：ASR 主链在
`pipeline.py::_process_voice` 把 `AsrResult.audit_dict()` 写进该处（含 not_oral /
emotion_bonus / audio_events / emotion_source）。信号写入点在情绪消费钩子里，
拿不到当轮 AsrResult 对象，但审计快照字段完整——用它重建 AsrResult，语义等价。
若调用方（例如未来的直接接线）已持有 AsrResult，可显式传入 `asr_result` 覆盖。
"""
from __future__ import annotations

import logging
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.rules.crisis import scan as scan_crisis
from app.db.models import CareSignal, Content
from app.domain.care.signal import normalize_label, should_record
from app.infra.asr.models import AsrResult
from app.services.pipeline_common import extra_get

logger = logging.getLogger("yishu.care.signal_writer")

_TEXT_REF_MAX = 512
_SOURCE_VOICE = "voice"


def _asr_result_from_content(content: Content) -> AsrResult:
    """从主链写入的审计快照重建 AsrResult（只取防误报与情绪相关字段）。"""
    audit = dict(extra_get(content, "audio_processing") or {})
    emotion = dict(content.emotion or {})
    label = emotion.get("emotion")
    return AsrResult(
        text=content.text or "",
        channel=str(audit.get("channel") or ""),
        # AsrResult.emotion 用 None 表示"未测得"，不要伪装成"平静"。
        emotion=str(label) if label else None,
        emotion_confidence=float(emotion.get("confidence") or 0.0),
        emotion_source=str(audit.get("emotion_source") or emotion.get("source") or "none"),
        emotion_model=emotion.get("model"),
        confidence=float(audit.get("confidence") or 0.0),
        audio_format=str(audit.get("audio_format") or ""),
        source_audio_sha256=str(audit.get("source_audio_sha256") or ""),
        audio_events=list(audit.get("audio_events") or []),
        emotion_bonus=bool(audit.get("emotion_bonus", False)),
        not_oral=bool(audit.get("not_oral", False)),
    )


def record_signal(
    db: Session,
    user_id: str,
    content: Content,
    asr_result: AsrResult | None = None,
) -> CareSignal | None:
    """把一条语音情绪落成 CareSignal；不该记或重复则跳过（幂等）。

    Args:
        db: 调用方的事务会话。**本函数不 commit**，落库由 pipeline 最外层统一提交；
            仅用 SAVEPOINT 隔离唯一索引冲突，避免 rollback 掉同事务的其他改动。
        user_id: 内容归属用户（真实 User.id）。
        content: 已落情绪的语音内容。
        asr_result: 可选；ASR 当轮结果。缺省时从 content.extra.audio_processing 重建。

    Returns:
        新建的 CareSignal（未 flush 到外层事务之外），跳过时返回 None。
    """
    asr = asr_result if asr_result is not None else _asr_result_from_content(content)
    emotion = dict(content.emotion or {})
    if not should_record(emotion.get("emotion"), asr):
        return None

    owner = str(user_id)
    rotation_seq = int(
        db.scalar(
            select(func.count())
            .select_from(CareSignal)
            .where(CareSignal.user_id == owner)
        )
        or 0
    ) + 1
    crisis_level = scan_crisis(content.text or "").level
    signal = CareSignal(
        user_id=owner,
        rotation_seq=rotation_seq,
        content_id=str(content.id),
        source=_SOURCE_VOICE,
        detected_label=normalize_label(emotion.get("emotion")),
        confidence=float(emotion.get("confidence") or 0.0),
        observed_at=datetime.now(UTC),
        text_ref=(content.text or "")[:_TEXT_REF_MAX],
        crisis_level=crisis_level,
        status="NEW",
    )
    try:
        # SAVEPOINT：唯一索引 (user_id, content_id, source) 命中时只回滚本条，
        # 不破坏 pipeline 事务里已经写好的 events.emotion / messages。
        with db.begin_nested():
            db.add(signal)
    except IntegrityError:
        logger.info("重复情绪信号已跳过 user=%s content=%s", owner, content.id)
        return None
    return signal


__all__ = ["record_signal"]
