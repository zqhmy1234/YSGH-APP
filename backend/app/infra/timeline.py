"""L0 TimelinePort adapter — binds the existing events/timeline data access.

只封装"取事件"这一数据访问能力；业务编排（批量计数、l3_lifecycle 派生、
URL 补全、游标/DTO 转换、两种响应形态）留在 L3 api/events.py。
"""
from __future__ import annotations

from fastapi import Depends
from sqlalchemy.orm import Session

from app.db.models import Event
from app.db.session import get_db
from app.ports.timeline import TimelinePageData, TimelinePort
from app.services.events.timeline import get_timeline, get_timeline_page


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
    ) -> TimelinePageData:
        events, has_more = get_timeline_page(
            self._db, user_id, level=level, status=status,
            pending=pending, limit=limit, cursor=cursor,
        )
        return TimelinePageData(events=tuple(events), has_more=has_more)

    def all_events(
        self,
        user_id: str,
        *,
        level: int | None = None,
        status: str | None = None,
        pending: bool = False,
    ) -> tuple[Event, ...]:
        return tuple(get_timeline(self._db, user_id, level=level, status=status, pending=pending))


def get_timeline_port(db: Session = Depends(get_db)) -> TimelinePort:
    return DbTimelineAdapter(db)


__all__ = ["DbTimelineAdapter", "get_timeline_port"]
