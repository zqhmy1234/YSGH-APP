# T2 服务间端点：App 星标收藏检索（2026-12-01 · #50）。
#
# 为什么单独一个模块：App 收藏落在 contents.extra.favorite_at，与 agent 的
# knowledge_collections 是两个域；放在 agent_file.py（674 行）会让它越过 600 行
# 结构棘轮阈值。本模块只做只读检索，不写、不签票。
"""App 星标收藏的服务间检索端点（#50）。"""
from __future__ import annotations

from fastapi import Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.contents.serializers import router
from app.api.deps import agent_service_user
from app.db.models import Content, User
from app.db.session import get_db
from app.infra.query_helpers import alive_clause
from app.ports.file_cards import FAVORITE_SNIPPET_CHARS, escape_like, summarize_text
from app.schemas.agent_file import AgentFavoritesOut
from app.schemas.common import ApiResponse


@router.get(
    "/agent/favorites", response_model=ApiResponse[AgentFavoritesOut], include_in_schema=False
)
def agent_search_favorites(
    query: str = Query("", max_length=100, description="在收藏正文里按字面量匹配"),
    limit: int = Query(20, ge=1, le=50),
    db: Session = Depends(get_db),
    user: User = Depends(agent_service_user),
):
    """#50：搜**App 侧收藏**（contents.extra.favorite_at），不是 knowledge_collections。

    两个域的根因：App 的星标收藏落在 contents.extra.favorite_at（favorites.py），
    而 agent 的 search_knowledge_collections 查的是 knowledge_collections 表；
    用户说"我收藏过的"时两边对不上。本端点补上 App 收藏的只读检索。

    归属/安全：user_id 来自服务间身份，只查本人未软删；正文只回单行摘要
    （≤200 字），敏感标记条目只回 id/时间、不回摘要。上限 50 条。
    """
    stmt = select(Content).where(
        Content.user_id == str(user.id),
        alive_clause(Content),
        Content.extra["favorite_at"].astext.isnot(None),
    )
    if query:
        pattern = f"%{escape_like(query)}%"
        stmt = stmt.where(Content.text.ilike(pattern, escape="\\"))
    rows = list(
        db.execute(
            stmt.order_by(Content.extra["favorite_at"].astext.desc()).limit(limit)
        ).scalars().all()
    )
    # 纵深防御：SQL 条件被改写也绝不带出别人的收藏。
    owned = [row for row in rows if str(row.user_id) == str(user.id)]
    items = [
        {
            "content_id": str(row.id),
            "content_type": row.content_type,
            "file_name": row.file_name,
            "favorite_at": (row.extra or {}).get("favorite_at"),
            "text_snippet": (
                ""
                if (row.sensitive_status or "正常") != "正常"
                else summarize_text(row.text, max_chars=FAVORITE_SNIPPET_CHARS)
            ),
            "sensitive": (row.sensitive_status or "正常") != "正常",
            "has_text": bool(str(row.text or "").strip()),
        }
        for row in owned
    ]
    return ApiResponse(
        data=AgentFavoritesOut(query=query, total=len(items), items=items)
    )
