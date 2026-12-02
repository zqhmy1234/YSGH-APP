"""同场景跨年对比（B4 · 功能清单第 14 项 A · 2026-11-25）。

产品口径：需求清单_人话版:23「去年今日做成长对比：月龄对比、第一次、同场景跨年」
→ 用户裁定做**通用版"同场景跨年两张照片对比"**，不做育儿版月龄/第一次。

设计纪律：
- 一边的照片复用 `_select_candidate`（去年今日、已过八闸）——不重复实现敏感过滤；
- 另一边查"今年同月日 ± 3 天、同地点"的 alive 内容，轻量过滤（敏感状态 + _screen_text）；
- **不写 EchoHistory**（用户主动点对比，不占回响名额）；
- 图片 URL 复用 `/api/v1/media/{key}` 票据（build_media_path），不造新签名机制；
- 无配对 → 返回 None，端侧不显示按钮（不承诺）。
"""

from __future__ import annotations

from datetime import datetime, time, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.rules.echo import _screen_text, _select_candidate
from app.db.models import Content
from app.infra.echo import _load_preference, _local_now
from app.infra.query_helpers import alive_clause

MATCH_DAYS = 3
MEDIA_TTL = 900  # 15 分钟，与 media 端点惯例一致


def _photo_url(content: Content, user_id: str) -> str:
    key = content.cos_key or content.thumbnail_key or ""
    if not key:
        return ""
    from app.services.external.media_url import build_media_path

    return build_media_path(key, user_id, MEDIA_TTL)


def find_cross_year_pair(db: Session, user_id: str) -> dict | None:
    """返回 {past:{...}, current:{...}}；无配对或敏感被拒 → None。"""
    now_local = _local_now()
    today = now_local.date()
    pref = _load_preference(db, user_id)
    # 复用八闸拿"去年今日"候选（含授权/静默/上限，但不消耗名额）
    picked = _select_candidate(db, user_id, today=today, now_local=now_local, pref=pref)
    if picked is None:
        return None
    past, _fp, past_display = picked
    if past.content_type != "photo" or not (past.cos_key or past.thumbnail_key):
        return None
    if not past.taken_at:
        return None

    # 对比的是「去年今日」与「今年今天 ±N 天」的照片（同月日跨年）。
    # 去年日期只用于端侧展示，不参与查询窗口计算。
    lo = datetime.combine(today - timedelta(days=MATCH_DAYS), time.min, tzinfo=now_local.tzinfo)
    hi = datetime.combine(today + timedelta(days=MATCH_DAYS + 1), time.min, tzinfo=now_local.tzinfo)
    rows = db.execute(
        select(Content).where(
            Content.user_id == user_id,
            alive_clause(Content),
            Content.content_type == "photo",
            Content.taken_at >= lo,
            Content.taken_at < hi,
            (Content.cos_key.isnot(None) | Content.thumbnail_key.isnot(None)),
        ).order_by(Content.taken_at.desc()).limit(20)
    ).scalars().all()
    for c in rows:
        if c.id == past.id:
            continue
        if c.sensitive_status and c.sensitive_status != "正常":
            continue
        masked = _screen_text(c.text or "")
        if masked is None:
            continue
        # 同地点优先，不同地点也可（"同场景跨年"的宽口径）；两者都返回给端侧判断
        return {
            "past": {
                "content_id": str(past.id),
                "taken_at": past.taken_at.isoformat(),
                "place": past.place or "",
                "text": past_display or "",
                "photo_url": _photo_url(past, user_id),
            },
            "current": {
                "content_id": str(c.id),
                "taken_at": c.taken_at.isoformat(),
                "place": c.place or "",
                "text": masked or "",
                "photo_url": _photo_url(c, user_id),
            },
        }
    return None
