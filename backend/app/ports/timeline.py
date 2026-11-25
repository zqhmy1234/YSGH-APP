"""TimelinePort: paged event retrieval (data access only).

契约修正（2026-11-25）：原 ports_extra.py 的 TimelinePage(status/items/next_cursor)
+ page(user_id,cursor,limit) 是幻想——真实实现 services/events/timeline.py 的
get_timeline_page 签名多 level/status/pending，返回 (list[Event], has_more)，
游标与 DTO 转换都在 L3 api/events.py 做。
Port 只封装"取一页事件"这一数据访问能力；业务编排（批量计数、生命周期派生、
URL 补全、两种响应形态）留在 L3。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from app.db.models import Event


@dataclass(frozen=True)
class TimelinePageData:
    events: tuple[Event, ...]
    has_more: bool


@runtime_checkable
class TimelinePort(Protocol):
    def page(
        self,
        user_id: str,
        *,
        level: int | None = None,
        status: str | None = None,
        pending: bool = False,
        limit: int = 20,
        cursor: str | None = None,
    ) -> TimelinePageData: ...

    def all_events(
        self,
        user_id: str,
        *,
        level: int | None = None,
        status: str | None = None,
        pending: bool = False,
    ) -> tuple[Event, ...]: ...
