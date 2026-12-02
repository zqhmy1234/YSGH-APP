"""TimelinePort L2 contract test + 3 negative probes.

原契约 TimelinePage(status/items/next_cursor) 与 page(user_id,cursor,limit) 是幻想。
真实 get_timeline_page 多 level/status/pending，返回 (events, has_more)，
游标/DTO 转换在 L3。Port 只封装取数，编排留 L3。
"""
from __future__ import annotations

import pytest
from app.infra.timeline import DbTimelineAdapter
from app.ports.timeline import TimelinePageData, TimelinePort


def test_contract_shape(db_user):
    db, user = db_user
    assert isinstance(DbTimelineAdapter(db), TimelinePort)
    # 契约只暴露取数能力，不含写操作/API 响应形态
    members = {m for m in dir(TimelinePort) if not m.startswith("_")}
    assert {"page", "all_events"} <= members
    assert not any(m.startswith(("create_", "confirm_", "merge_")) for m in members)


def test_negative_empty_page(db_user):
    db, user = db_user
    page = DbTimelineAdapter(db).page(str(user.id), limit=20)
    assert isinstance(page, TimelinePageData)
    assert page.events == () and page.has_more is False


def test_negative_invalid_cursor_raises(db_user):
    db, user = db_user
    with pytest.raises(ValueError):
        DbTimelineAdapter(db).page(str(user.id), cursor="not-a-valid-cursor")


def test_negative_contract_no_api_shape():
    """契约不含 status/next_cursor——那是 L3 响应形态，不是数据访问返回。"""
    from app.ports.timeline import TimelineEventView as V
    from app.ports.timeline import TimelinePageData as D

    fields = set(D.__dataclass_fields__)
    assert fields == {"events", "has_more"}
    # View 不含 SQLAlchemy 状态（L2 不得反向依赖 L0）
    assert not any(hasattr(V, attr) for attr in ("_sa_instance_state", "metadata"))
