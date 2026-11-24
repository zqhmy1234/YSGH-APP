"""SearchPort L2 contract test + 3 negative probes (design §3.4 rule 4).

The §3.2 dataclass SearchQuery/Hit/Result were fiction (no intent/offset/
total/person_id). Real pydantic models moved to ports/search.py as the single
source of truth; schemas/search.py re-exports. DomainSearchService (L1) now
implements SearchPort with user_id bound at construction.
"""
from __future__ import annotations

import pytest
from app.domain.search import DomainSearchService
from app.ports.search import SearchPort, SearchQuery, SearchResult
from app.schemas.search import SearchQuery as SchemaQuery

pytestmark = pytest.mark.integration


def test_contract_types_are_single_source():
    """schemas 的 SearchQuery 必须就是 ports 的那个类（re-export，非副本）。"""
    assert SchemaQuery is SearchQuery
    assert isinstance(DomainSearchService(user_id="u"), SearchPort)


def test_query_fields_match_reality():
    """契约必须有真实实现依赖的字段（幻想契约缺这些）。"""
    q = SearchQuery(q="去年的照片", intent="image", person_id="p1", offset=5, limit=10)
    assert q.intent == "image" and q.offset == 5 and q.person_id == "p1"


# ---- 3 negative probes -------------------------------------------------- #
def test_negative_invalid_query_rejected():
    """负向探针1：空查询 / 非法 intent / 越界 limit 被 pydantic 挡住。"""
    from pydantic import ValidationError

    for kwargs in (
        {"q": ""},
        {"q": "x", "intent": "bogus"},
        {"q": "x", "limit": 999},
        {"q": "x", "offset": -1},
    ):
        with pytest.raises(ValidationError):
            SearchQuery(**kwargs)


def test_negative_user_bound_at_construction():
    """负向探针2：user_id 绑定在 port 实例上（query 里没有该字段）。"""
    assert "user_id" not in SearchQuery.model_fields
    a = DomainSearchService(user_id="user-a")
    b = DomainSearchService(user_id="user-b")
    assert a._user_id == "user-a" and b._user_id == "user-b"


def test_negative_port_result_shape(db_user):
    """负向探针3：search() 返回 SearchResult（含 total/has_more/latency），非幻想 dataclass。"""
    db, user = db_user
    port = DomainSearchService(db, user_id=str(user.id))
    result = port.search(SearchQuery(q="完全不存在的查询词xyz123", limit=5))
    assert isinstance(result, SearchResult)
    assert hasattr(result, "total") and hasattr(result, "has_more")
    assert isinstance(result.hits, list) and result.total >= 0
