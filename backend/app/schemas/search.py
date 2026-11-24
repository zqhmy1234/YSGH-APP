"""检索 API schema — re-export from L2 contract (单一真源，2026-11-25)。

原在此处的 pydantic 模型已移入 app/ports/search.py：契约层是类型真源，
API 层向下依赖契约（方向正确），rag 实现与 L3 共用同一组类型。
"""
from app.ports.search import SearchHit, SearchQuery, SearchResult

__all__ = ["SearchQuery", "SearchHit", "SearchResult"]
