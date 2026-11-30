"""L0 TimelinePort adapter — binds the existing events/timeline data access.

只封装"取事件"这一数据访问能力；业务编排（批量计数、l3_lifecycle 派生、
URL 补全、游标/DTO 转换、两种响应形态）留在 L3 api/events.py。
"""
from __future__ import annotations

from datetime import datetime

from fastapi import Depends
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.ports.timeline import TimelineEventView, TimelinePageData, TimelinePort
from app.services.events.timeline import get_timeline, get_timeline_page


def _to_view(e) -> TimelineEventView:
    """ORM Event → frozen View（L2 契约不碰 SQLAlchemy 对象）。"""
    return TimelineEventView(
        id=str(e.id), level=e.level, title=e.title, title_source=e.title_source,
        cover_content_id=str(e.cover_content_id) if e.cover_content_id else None,
        start_time=e.start_time, end_time=e.end_time, place=e.place,
        emotion=e.emotion, sensitivity=e.sensitivity, confidence=e.confidence,
        status=e.status, generated_by=e.generated_by,
    )


class DbTimelineAdapter:
    def __init__(self, db: Session) -> None:
        self._db = db

    def page(
        self,
        user_id: str,
        *,
        level: int | None = None,
        status: str | None = None,
        pending: bool = False,
        limit: int = 20,
        cursor: str | None = None,
        since: datetime | None = None,
    ) -> TimelinePageData:
        events, has_more = get_timeline_page(
            self._db, user_id, level=level, status=status,
            pending=pending, limit=limit, cursor=cursor, since=since,
        )
        return TimelinePageData(events=tuple(_to_view(e) for e in events), has_more=has_more)

    def all_events(
        self,
        user_id: str,
        *,
        level: int | None = None,
        status: str | None = None,
        pending: bool = False,
    ) -> tuple[TimelineEventView, ...]:
        return tuple(_to_view(e) for e in get_timeline(self._db, user_id, level=level, status=status, pending=pending))


def get_timeline_port(db: Session = Depends(get_db)) -> TimelinePort:
    return DbTimelineAdapter(db)


__all__ = ["DbTimelineAdapter", "get_timeline_port"]
