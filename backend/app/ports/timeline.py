"""TimelinePort: paged event retrieval (data access only).

契约修正（2026-11-25）：原 ports_extra.py 的 TimelinePage(status/items/next_cursor)
+ page(user_id,cursor,limit) 是幻想——真实实现 services/events/timeline.py 的
get_timeline_page 签名多 level/status/pending，返回 (list[Event], has_more)，
游标与 DTO 转换都在 L3 api/events.py 做。

审判修正（P1-1）：初版契约直接抱 SQLAlchemy Event ORM（L2→L0 反向依赖，违反
"No port may import SQLAlchemy"）。改为 frozen View DTO——adapter 把 ORM 映射成
纯数据，L2 不再 import db 层。字段覆盖 L3 _to_out 读取的全部 Event 字段。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol, runtime_checkable


@dataclass(frozen=True)
class TimelineEventView:
    """L3 可见的事件视图——不含 SQLAlchemy 状态，字段对齐 L3 读取需要。"""
    id: str
    level: int
    title: str | None
    title_source: str | None
    cover_content_id: str | None
    start_time: datetime | None
    end_time: datetime | None
    place: str | None
    emotion: dict[str, Any] | None
    sensitivity: str | None
    confidence: float | None
    status: str
    generated_by: str


@dataclass(frozen=True)
class TimelinePageData:
    events: tuple[TimelineEventView, ...]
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
        since: datetime | None = None,
    ) -> TimelinePageData:
        """Raises ValueError: 游标格式非法（L3 映射 422 EVENT_007，不静默回第一页）。

        ``since``（2026-12-01 加）：只要 ``start_time >= since`` 的事件。agent 端的
        ``GET /events/agent`` 需要「最近 N 天」，此前端口没有这个参数，调用方只能在
        L3 直接 import 服务实现——那会绕过 TimelinePort 切片，被边界门禁判违规。
        加到端口上是把已有的服务能力显式化，不改默认行为（None = 不限制）。
        """

    def all_events(
        self,
        user_id: str,
        *,
        level: int | None = None,
        status: str | None = None,
        pending: bool = False,
    ) -> tuple[TimelineEventView, ...]: ...
