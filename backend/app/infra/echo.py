"""L0 数据原语：回响的纯 DB 查询与写入（2026-11-25 返工拆分）。

按用户分层：业务判定与编排已上移到 L3 api/rules/echo.py；本模块只保留
"读一张表 / 写一条记录"这类无判定的数据访问原语，供 L3 编排调用。
八闸语义、幂等键、fail-closed 口径均在 L3 规则层，逐字保留。
"""
from __future__ import annotations

import logging
import uuid
from datetime import date, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.timeutil import local_now
from app.db.models import EchoExclusion, EchoHistory, EchoPreference, ProfileSensitive

logger = logging.getLogger("yishu.echo")

COOLDOWN_DAYS = 30
_DEFAULT_PREFERENCE = {"enabled": True, "quiet_start": "22:00", "quiet_end": "08:00",
                       "max_per_day": 1, "channels": "in_app"}
PROFILE_BLOCK_DISPOSITIONS = {"forbid", "caution", "review"}
PROFILE_DISPOSITIONS = {"allow", "mention", "caution", "review", "forbid"}

def _fingerprint(content_id: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"echo:{content_id}"))


def _local_now() -> datetime:
    """本地时间（日界按本地口径：修复审查 MINOR——原按 UTC 日界，本地 0:00-8:00
    会被算到前一天）

    2026-09-25（功能修复波 D04-1）：**改为委托 `app.core.timeutil.local_now()`**。
    本函数原用 `datetime.now().astimezone()`＝**服务器本地**，在 UTC 容器里等于 UTC（修复无效）；
    而事件聚合 L1 又另走 UTC 默认 ⇒ 「同一云侧两套日界」是 P0 缺陷 D04-1 的根因。
    现云侧日界统一到 `APP_LOCAL_TZ`（单一来源，不依赖容器 TZ）。
    """
    return local_now()


# ---------------------------------------------------------------- B4 八闸
def _load_preference(db: Session, user_id: str) -> dict:
    """闸1/2/3 状态源：echo_preference 表。无行时返回建表默认（保持内测前行为）。"""
    row = db.get(EchoPreference, user_id)
    if row is None:
        return dict(_DEFAULT_PREFERENCE)
    return {
        "enabled": bool(row.enabled),
        "quiet_start": row.quiet_start,
        "quiet_end": row.quiet_end,
        "max_per_day": int(row.max_per_day),
        "channels": row.channels,
    }

def _daily_shown(db: Session, user_id: str, today: date) -> int:
    """当日已展示条数。用 shown_date 列（与唯一索引同源），不再用 shown_at 推导，
    避免 DB 时钟与应用 APP_LOCAL_TZ 漂移导致同一天两套口径（审判 P2-5）。"""
    return db.scalar(
        select(func.count())
        .select_from(EchoHistory)
        .where(
            EchoHistory.user_id == user_id,
            EchoHistory.shown_date == today,
            EchoHistory.action != "dismiss",
        )
    ) or 0


def _recently_shown_fingerprints(db: Session, user_id: str, now: datetime) -> set[str]:
    """闸6：30 天内展示过的 fingerprint（per-content 冷却，状态源 echo_history）。"""
    cutoff = (now - timedelta(days=COOLDOWN_DAYS)).date()
    rows = db.execute(
        select(EchoHistory.fingerprint).where(
            EchoHistory.user_id == user_id,
            EchoHistory.action == "respond",
            EchoHistory.shown_date >= cutoff,
        )
    ).scalars().all()
    return {r for r in rows if r}


def _load_exclusions(db: Session, user_id: str, today: date):
    """闸8 用户显式排除：person(人名) / word(词) / date_range(日期段) 三类。

    返回 (words, people, blocked_date)，供逐候选过滤；DB 直写旧数据时容错跳过非法行。
    """
    words: list[str] = []
    people: list[str] = []
    blocked = False
    rows = db.execute(
        select(EchoExclusion).where(EchoExclusion.user_id == user_id)
    ).scalars().all()
    for r in rows:
        if r.kind == "word" and (r.word or "").strip():
            words.append(r.word.strip())
        elif r.kind == "person" and (r.word or "").strip():
            people.append(r.word.strip())
        elif r.kind == "date_range":
            try:
                lo = r.date_from.date() if hasattr(r.date_from, "date") else r.date_from
                hi = r.date_to.date() if hasattr(r.date_to, "date") else r.date_to
                if lo and hi and lo <= today <= hi:
                    blocked = True
                elif lo and not hi and today >= lo:
                    blocked = True
                elif hi and not lo and today <= hi:
                    blocked = True
            except (TypeError, AttributeError):
                continue
    return words, people, blocked


def upsert_profile_sensitive(
    db: Session,
    user_id: str,
    topic: str,
    disposition: str = "forbid",
    evidence: list | None = None,
    locked: bool = False,
) -> ProfileSensitive:
    """画像敏感增/改：(user_id, topic_hash) 原子查重；数据库不写明文。

    R2#13 竞态修复：原 SELECT 查重 → INSERT 有并发窗口（同 (user_id, topic) 双插
    败者 IntegrityError 500）——唯一约束 profile_sensitive_user_id_topic_hash_key 兜底，
    但未捕获异常。现改 ON CONFLICT DO UPDATE 原子 upsert（单语句，无竞态窗口）。

    locked=True 为用户显式标记（永不过期语义强化）；返回值即最新行。
    """
    if disposition not in PROFILE_DISPOSITIONS:
        raise ValueError(f"disposition 非法：{disposition}（可选 {sorted(PROFILE_DISPOSITIONS)}）")
    topic = topic.strip()
    if not topic:
        raise ValueError("topic 不能为空")
    from sqlalchemy.dialects.postgresql import insert as pg_insert

    from app.services.profile_sensitive_crypto import encrypt_topic

    topic_enc, topic_hash = encrypt_topic(topic)
    evidence_list = list(evidence) if evidence else []
    stmt = (
        pg_insert(ProfileSensitive)
        .values(
            user_id=user_id, topic_enc=topic_enc, topic_hash=topic_hash,
            disposition=disposition,
            evidence=evidence_list, locked=locked,
        )
        .on_conflict_do_update(
            index_elements=[ProfileSensitive.user_id, ProfileSensitive.topic_hash],
            set_={
                "disposition": disposition,
                "evidence": evidence_list,
                "locked": locked,
                "updated_at": func.now(),
            },
        )
    )
    db.execute(stmt)
    db.commit()
    # 强制过期 identity-map 缓存：Core 写不会更新 ORM 对象（expire_on_commit=False），
    # 不 expire 则重查返回旧值（如 disposition 仍是插入时的值）
    db.expire_all()
    return db.execute(
        select(ProfileSensitive).where(
            ProfileSensitive.user_id == user_id, ProfileSensitive.topic_hash == topic_hash
        )
    ).scalar_one()


def delete_profile_sensitive(db: Session, user_id: str, topic: str) -> bool:
    """画像敏感删（B1-6）：删除该用户该话题；不存在返回 False"""
    from app.services.profile_sensitive_crypto import topic_digest

    digest = topic_digest(topic)
    row = db.execute(
        select(ProfileSensitive).where(
            ProfileSensitive.user_id == user_id, ProfileSensitive.topic_hash == digest
        )
    ).scalar_one_or_none()
    if row is None:
        return False
    db.delete(row)
    db.commit()
    return True


def list_profile_sensitive(
    db: Session, user_id: str, disposition: str | None = None
) -> list[ProfileSensitive]:
    """画像敏感查（B1-6）：列出该用户全部话题（可按处置级别过滤），按更新时间倒序"""
    q = select(ProfileSensitive).where(ProfileSensitive.user_id == user_id)
    if disposition:
        if disposition not in PROFILE_DISPOSITIONS:
            raise ValueError(f"disposition 非法：{disposition}")
        q = q.where(ProfileSensitive.disposition == disposition)
    q = q.order_by(ProfileSensitive.updated_at.desc())
    return db.execute(q).scalars().all()


def _create_echo_message(db: Session, user_id: str, snapshot: dict) -> None:
    """建发 in-app echo 消息（payload=回响快照，R9 批次3）

    事务边界：EchoHistory 已由调用方 commit；本函数 create_message(flush)+commit
    独立落库。消息建发失败不阻断回响本体（回响查询是主产物），但 logger.error
    显式记录原因——违反「结果不允许静默」军规的兜底是日志而非吞异常。
    """
    text = (snapshot.get("text") or "").strip()
    ctype = snapshot.get("content_type") or "text"
    body_hint = {
        "photo": "去年今天的一张照片",
        "voice": "去年今天的一段声音",
    }.get(ctype, "去年今天的一段文字")
    body = (text[:40] + "…") if len(text) > 40 else (text or body_hint)
    try:
        from app.services.notify import create_message

        create_message(
            db,
            user_id,
            channel="in_app",
            msg_type="echo",
            title="时间胶囊 · 去年今天",
            body=body,
            payload=snapshot,
        )
        db.commit()
    except Exception:
        db.rollback()
        logger.error(
            "echo 消息建发失败（回响本体不受影响）user=%s content=%s",
            user_id,
            snapshot.get("content_id"),
            exc_info=True,
        )


def dismiss_echo(db: Session, user_id: str, content_id: str) -> None:
    """划掉：不再出现（B5-a 回响交互；按 fingerprint 幂等）"""
    db.add(
        EchoHistory(
            user_id=user_id,
            event_id=None,
            action="dismiss",
            fingerprint=_fingerprint(content_id),
            shown_date=_local_now().date(),
        )
    )
    db.commit()
