"""第 6 项定时关怀派发编排（DB + HTTP，规则零 LLM）。

## 为什么走 HTTP 端点而不是在 services 里直调 agent

设计稿 §一/§七要求「走正规 POST /api/v1/chat/messages」：persona/digest 注入、
response_brief、生成态护栏、共情检查（含 t1 fail-closed）、thread_id 历史、同一 Agent
全都在这条链路上。在 services 层直调 `call_agent_chat` 会绕过这些护栏且 hidden 消息
不会落库（用户页过滤依赖 chat_messages.hidden）。故本模块用 **httpx 带内部头回调本后端**：
    X-CareScheduler-Token / X-Care-Target-User-Id → api/chat.py::_chat_actor
    body.hidden=true + care_observation=true + crisis_level/cadence_tier
Agent 上下文由 checkpointer 提供（含 hidden 行），用户历史查询默认过滤 hidden=true。

唯一例外是 t2/t3 危机旁路：固定话术 + 0 次 LLM，直接落两条 ChatMessage，不进 agent。

## 并发与重试
先回滚超过 10 分钟的 CLAIMED（最多 3 次），再用 `FOR UPDATE SKIP LOCKED` 抢占 NEW，
避免多 cron 实例重复代发。失败写 FAILED + 原因，下一轮重新扫（retry_count 累加）。
"""
from __future__ import annotations

import json
import logging
import uuid
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import func, select, update
from sqlalchemy import text as sa_text

from app.api.rules import crisis as crisis_rules
from app.core.config import settings
from app.db.models import CareFallbackCooldown, CareSignal, ChatMessage
from app.db.session import SessionLocal
from app.domain.care.cadence import LOCAL_TZ, CareHistory, decide_dispatch
from app.domain.care.template_selector import select_templates
from app.services.notify import create_message

logger = logging.getLogger("yishu.care.dispatcher")

_POOL_PATH = Path(__file__).resolve().parents[4] / "docs/copy_library/template_pool.json"
_CLAIM_TIMEOUT = timedelta(minutes=10)
_MAX_ROLLBACKS = 3
_STATUS_NEW = "NEW"
_STATUS_CLAIMED = "CLAIMED"
_STATUS_SENT = "SENT"
_STATUS_SKIPPED = "SKIPPED"
_STATUS_FAILED = "FAILED"


def _load_pool() -> list[dict]:
    return list(json.loads(_POOL_PATH.read_text(encoding="utf-8"))["pool"])


def _observation_text(signal: CareSignal, sentences: list[str], tier: str) -> str:
    """组装发给 Agent 的**隐藏消息**：情绪观察 + 风格参考（不是让模型照抄的话术）。

    禁止把模板写进 sp（会影响所有对话）；它们只随本条消息进本轮上下文。
    """
    lines = [
        "【系统转述的情绪观察｜不是用户亲口说的】",
        f"用户在语音里流露出 {signal.detected_label} 的情绪（信号 {signal.id}）。",
        f"本轮措辞档位：{tier}。下面是风格参考句，按当下情境自然回应，不要照抄：",
    ]
    lines.extend(f"- {sentence}" for sentence in sentences)
    return "\n".join(lines)


def _locate_conversation(db, user_id: str, content_id: str | None) -> str:
    """附件反查优先，否则取最近会话；都没有则新建 conversation_id。"""
    if content_id:
        needle = json.dumps({"attachments": [{"ref": content_id}]}, ensure_ascii=False)
        found = db.execute(
            select(ChatMessage.conversation_id)
            .where(
                ChatMessage.user_id == user_id,
                sa_text("payload @> CAST(:needle AS jsonb)"),
            )
            .order_by(ChatMessage.created_at.desc())
            .limit(1),
            {"needle": needle},
        ).scalar_one_or_none()
        if found is not None:
            return str(found)

    found = db.execute(
        select(ChatMessage.conversation_id)
        .where(ChatMessage.user_id == user_id)
        .group_by(ChatMessage.conversation_id)
        .order_by(func.max(ChatMessage.created_at).desc())
        .limit(1)
    ).scalar_one_or_none()
    return str(found) if found is not None else str(uuid.uuid4())


def _history(db, user_id: str, now: datetime) -> tuple[CareHistory, datetime | None]:
    """近 3 天 SENT/FAILED 汇总 + 用户级兜底冷却时间。"""
    since = now - timedelta(days=3)
    rows = db.execute(
        select(CareSignal.status, CareSignal.terminal_at).where(
            CareSignal.user_id == user_id,
            CareSignal.status.in_((_STATUS_SENT, _STATUS_FAILED)),
            CareSignal.terminal_at.is_not(None),
            CareSignal.terminal_at >= since,
        )
    ).all()
    today_start = datetime.combine(now.astimezone(LOCAL_TZ).date(), time.min, tzinfo=LOCAL_TZ)
    sent_today = sum(
        1 for status, at in rows if status == _STATUS_SENT and at is not None and at >= today_start
    )
    sent_3d = sum(1 for status, _ in rows if status == _STATUS_SENT)
    failed_3d = sum(1 for status, _ in rows if status == _STATUS_FAILED)
    last_fallback_at = db.scalar(
        select(CareFallbackCooldown.last_fallback_at).where(CareFallbackCooldown.user_id == user_id)
    )
    return CareHistory(sent_today, sent_3d, failed_3d), last_fallback_at


def _send_via_endpoint(
    *,
    user_id: str,
    conversation_id: str,
    message: str,
    crisis_level: str | None,
    cadence_tier: str | None,
) -> tuple[str, str]:
    """内部身份回调正规聊天端点；返回 (conversation_id, reply_text)。"""
    token = settings.care_scheduler_token
    if not token:
        raise RuntimeError("care_scheduler_token 未配置：内部代发通道关闭")
    url = f"{settings.base_url.rstrip('/')}/api/v1/chat/messages"
    headers = {
        "Content-Type": "application/json",
        "X-CareScheduler-Token": token,
        "X-Care-Target-User-Id": user_id,
    }
    body: dict[str, Any] = {
        "conversation_id": conversation_id,
        "content": message,
        "hidden": True,
        "care_observation": True,
    }
    if crisis_level:
        body["crisis_level"] = crisis_level
    if cadence_tier:
        body["cadence_tier"] = cadence_tier
    with httpx.Client(timeout=settings.agent_service_timeout_s) as client:
        response = client.post(url, json=body, headers=headers)
    if response.status_code >= 400:
        raise RuntimeError(f"care dispatch HTTP {response.status_code}: {response.text[:200]}")
    data = response.json()["data"]
    return str(data["conversation_id"]), str(data["reply"]["text"])


def _bypass_crisis(db, user_id: str, conversation_id: str, observation: str, level: str) -> str:
    """t2/t3 固定话术旁路：0 次 LLM，hidden 观察行 + 可见固定回复行。"""
    db.add(
        ChatMessage(
            user_id=user_id,
            conversation_id=conversation_id,
            role="user",
            content=observation,
            kind="user",
            hidden=True,
        )
    )
    reply_text = crisis_rules.t3_reply() if level == "t3" else crisis_rules.t2_reply()
    db.add(
        ChatMessage(
            user_id=user_id,
            conversation_id=conversation_id,
            role="assistant",
            content=reply_text,
            kind="bubble",
        )
    )
    return reply_text


def _notify(db, user_id: str, conversation_id: str, signal_ids: tuple[str, ...], title: str) -> None:
    """消息中心 care_followup 通知：payload 带真实 conversation_id（UUID）供端侧跳转。"""
    create_message(
        db,
        user_id,
        channel="in_app",
        msg_type="care_followup",
        title=title,
        body="有消息在等你",
        payload={"conversation_id": conversation_id, "signal_ids": list(signal_ids)},
    )


def _write_terminal(
    signals: list[CareSignal],
    *,
    status: str,
    decision: str,
    reason: str = "",
    now: datetime,
    failed: bool = False,
) -> None:
    for signal in signals:
        signal.status = status
        signal.decision = decision
        if reason:
            signal.skip_reason = reason
        signal.terminal_at = now
        if failed:
            signal.retry_count = int(signal.retry_count or 0) + 1


def scan_and_dispatch(db=None, *, dry_run: bool = False) -> dict[str, int]:
    """扫 NEW 信号 → 规则决策 → 代发/跳过/失败，返回计数（供 cron JSON 输出）。

    `db` 缺省自建 SessionLocal；测试可传入 mock/独立会话。`dry_run=True` 只读不写。
    """
    counts = {"scanned": 0, "sent": 0, "skipped": 0, "failed": 0}
    own_session = db is None
    if own_session:
        db = SessionLocal()
    try:
        now = datetime.now(UTC)
        if not dry_run:
            # 超时的 CLAIMED 回滚（最多 3 次），防止崩溃后信号永久卡死。
            stale = db.execute(
                select(CareSignal).where(
                    CareSignal.status == _STATUS_CLAIMED,
                    CareSignal.claimed_at < now - _CLAIM_TIMEOUT,
                    CareSignal.rollback_count < _MAX_ROLLBACKS,
                )
            ).scalars().all()
            for signal in stale:
                signal.status = _STATUS_NEW
                signal.claimed_at = None
                signal.rollback_count = int(signal.rollback_count or 0) + 1

        stmt = (
            select(CareSignal)
            .where(CareSignal.status == _STATUS_NEW)
            .order_by(CareSignal.user_id, CareSignal.created_at, CareSignal.id)
        )
        if not dry_run:
            stmt = stmt.with_for_update(skip_locked=True)
        rows = list(db.execute(stmt).scalars().all())
        counts["scanned"] = len(rows)

        groups: dict[str, list[CareSignal]] = {}
        for signal in rows:
            groups.setdefault(str(signal.user_id), []).append(signal)

        pool = _load_pool() if groups else []
        for user_id, signals in groups.items():
            history, last_fallback_at = _history(db, user_id, now)
            decision = decide_dispatch(
                signals,
                local_now=now,
                sent_last_3d=history,
                last_care_at=last_fallback_at,
            )
            signal_ids = tuple(str(signal.id) for signal in signals)

            if dry_run:
                if decision.action == "skip":
                    counts["skipped"] += len(signals)
                else:
                    counts["sent"] += len(signals)
                continue

            # 抢占：CLAIMED 后再做事，崩溃恢复由上面的超时回滚兜底。
            db.execute(
                update(CareSignal)
                .where(CareSignal.id.in_([signal.id for signal in signals]))
                .values(status=_STATUS_CLAIMED, claimed_at=now)
            )

            if decision.action == "skip":
                _write_terminal(
                    signals, status=_STATUS_SKIPPED, decision="SKIPPED", reason=decision.reason, now=now
                )
                counts["skipped"] += len(signals)
                continue

            first = signals[0]
            conversation_id = _locate_conversation(db, user_id, first.content_id)
            if decision.action == "bypass_crisis":
                text = _observation_text(first, [], "crisis")
                _bypass_crisis(db, user_id, conversation_id, text, decision.crisis_level or "t2")
                _write_terminal(
                    signals, status=_STATUS_SENT, decision="BYPASS_CRISIS", reason=decision.reason, now=now
                )
                _notify(db, user_id, conversation_id, signal_ids, "有件重要的事想跟你说")
                counts["sent"] += len(signals)
                continue

            if decision.action == "fallback":
                sentences = ["我在，不急着说，陪你待一会儿。"]
                tier = "companion"
            else:
                sentences = select_templates(
                    pool,
                    rotation_seq=int(first.rotation_seq or 1),
                    detected_label=str(first.detected_label or "other"),
                    streak_days=history.sent_last_3d,
                    local_hour=now.astimezone(LOCAL_TZ).hour,
                )
                tier = decision.cadence_tier or "normal"
            if not sentences:
                _write_terminal(
                    signals, status=_STATUS_SKIPPED, decision="SKIPPED", reason="no_template", now=now
                )
                counts["skipped"] += len(signals)
                continue

            try:
                resolved_conv, _reply = _send_via_endpoint(
                    user_id=user_id,
                    conversation_id=conversation_id,
                    message=_observation_text(first, sentences, tier),
                    crisis_level=first.crisis_level if first.crisis_level != "none" else None,
                    cadence_tier=tier,
                )
            except Exception as exc:  # noqa: BLE001 —— 失败如实记 FAILED，下一轮重试
                logger.warning("care dispatch failed user=%s kind=%s", user_id, type(exc).__name__)
                _write_terminal(
                    signals,
                    status=_STATUS_FAILED,
                    decision="FAILED",
                    reason=f"{type(exc).__name__}: {exc}"[:200],
                    now=now,
                    failed=True,
                )
                # 不 rollback：HTTP 失败不毒化 DB 事务，rollback 会把前面用户
                # 已经写好的 SENT 行一起撤销（不可接受）。
                counts["failed"] += len(signals)
                continue

            _write_terminal(
                signals, status=_STATUS_SENT, decision=decision.action.upper(), reason=decision.reason, now=now
            )
            if decision.action == "fallback":
                db.execute(
                    update(CareFallbackCooldown)
                    .where(CareFallbackCooldown.user_id == user_id)
                    .values(last_fallback_at=now)
                )
                if db.execute(
                    select(CareFallbackCooldown.user_id).where(CareFallbackCooldown.user_id == user_id)
                ).scalar_one_or_none() is None:
                    db.add(CareFallbackCooldown(user_id=user_id, last_fallback_at=now))
            _notify(db, user_id, resolved_conv, signal_ids, "想和你说说话")
            counts["sent"] += len(signals)

        if not dry_run:
            db.commit()
        return counts
    except Exception:
        if own_session:
            db.rollback()
        raise
    finally:
        if own_session:
            db.close()


__all__ = ["scan_and_dispatch"]
