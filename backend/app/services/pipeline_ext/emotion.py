"""emotion.py —— B5a 语音域钩子：情绪落库后消费

任务归属：Wave 4 Agent J（B5a 客户端/消费域）独占本文件。
实现（J-5 + J-6 数据/通知联动）：
- 语音情绪（PR#1 已实现：emotion/confidence/source/actionable）联动事件层
- events.emotion 写入（模型字段已存在，现零写入）：主导+峰值结构（对齐 B5a §3）
- 情绪信号落库（第 6 项 v6：替代已下线的 notify.maybe_send_emotion_care；
  只写 care_signals，发不发由定时 job 的确定性规则决定）

接线说明（R2#2 事务边界修订）：enrich_content_emotion（pipeline.py）完成本地情绪
增强后已调用本钩子（pipeline.py 内 consume_emotion(db, content)），初始 funasr
通道 emotion 恒"平静"（enrich 才产出真情绪）的联动缺口已闭环。
**本钩子（consume_emotion 全链）不 commit**：notify.create_message 已在 R2#2 改为
只 db.flush([msg]) 不 commit（此前其在 create_message 内 db.commit() 被管线事务
调用时嵌套 commit，破坏主事务原子性，与本文件"不提交"头注不符）；events.emotion
联动与消息落库统一由最外层编排者 commit（管线 process_content 主提交 /
情绪任务 enrich_content_emotion 自身 commit）。本钩子幂等安全（重复调用只刷新
events.emotion；关怀/voice_done 由 msg_type 幂等键控制）。
"""
from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from sqlalchemy import select

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from app.db.models import Content

logger = logging.getLogger("yishu.pipeline_ext.emotion")

# 与 asr.EMOTION_ACTION_THRESHOLD 对齐（避免循环 import，本地常量）
EMOTION_ACTION_THRESHOLD = 0.7


def _emotion_merge_from_content(content: Content) -> dict | None:
    """把 content.emotion 归一化为事件层 dominant/peak 结构（对齐 B5a §3）。

    平静/无情绪不联动事件层（不覆盖事件既有的真实情绪标记）。
    """
    emo = content.emotion or {}
    emotion = str(emo.get("emotion") or "平静")
    if emotion == "平静":
        return None
    confidence = float(emo.get("confidence") or 0.0)
    source = str(emo.get("source") or "none")
    return {
        "emotion": emotion,
        "confidence": confidence,
        "source": source,
        "dominant": {
            "emotion": emotion,
            "confidence": confidence,
            "source": source,
        },
        "peak": {
            "emotion": emotion,
            "confidence": confidence,
            "source": source,
        },
        "actionable": bool(emo.get("actionable")),
    }


def _link_events_emotion(db: Session, content: Content) -> None:
    """语音内容情绪写入其所属事件 events.emotion（主导+峰值，J-5）。

    只联动非软删事件；调用方（pipeline）在统一事务末尾 commit，
    本钩子只做内存改动不提交（避免嵌套事务）。
    """
    if content.content_type != "voice":
        return
    merge = _emotion_merge_from_content(content)
    if merge is None:
        return

    from app.db.models import Event, EventItem

    events = list(
        db.scalars(
            select(Event)
            .join(EventItem, EventItem.event_id == Event.id)
            .where(
                EventItem.content_id == content.id,
                Event.deleted_at.is_(None),
            )
        )
    )
    for event in events:
        current = dict(event.emotion or {})
        current.update(merge)  # 主导+峰值+来源+actionable（保持历史字段不丢）
        event.emotion = current
    if events:
        logger.info("events.emotion 联动 content=%s events=%d", content.id, len(events))


def consume_emotion(db: Session, content: Content) -> None:
    """情绪落库后消费：① events.emotion 联动 ② voice_done 通知 ③ 情绪信号落库。

    幂等安全：events.emotion 刷新幂等；voice_done 由 msg_type 语义去重；
    care_signals 由 (user_id, content_id, source) 唯一索引去重（冲突跳过）。
    """
    # ① 事件层联动
    try:
        _link_events_emotion(db, content)
    except Exception:  # noqa: BLE001 —— 事件层联动失败不阻断主流程
        logger.exception("events.emotion 联动失败 content=%s", content.id)

    # ② voice_done 通知（仅语音、处理完成、有文本时）
    try:
        from app.services.notify import maybe_notify_voice_done

        maybe_notify_voice_done(db, content)
    except Exception:  # noqa: BLE001 —— 通知失败不阻断主流程
        logger.exception("voice_done 通知失败 content=%s", content.id)

    # ③ 情绪信号落库（第 6 项 v6，替换原 maybe_send_emotion_care 触发点）：
    #    旧链路会当场写 care_followup 消息，现改为只写 care_signals；
    #    发不发、怎么发由后续定时 job 全确定性决定，杜绝双发。
    #    仅语音记录（文字内容的 emotion 一般是用户转述，不是声学观察）。
    if content.content_type == "voice":
        try:
            from app.services.care.signal_writer import record_signal

            record_signal(db, str(content.user_id), content)
        except Exception:  # noqa: BLE001 —— 信号写入失败不阻断主流程
            logger.exception("情绪信号写入失败 content=%s", content.id)
