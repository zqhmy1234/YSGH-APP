"""Agent 服务间端点的精确漂移守卫。

文件名的 "six" 是历史遗留（plan §3.3 当初只有六个业务端点），现在实际端点
远多于六个——memory/person/persona/echo/file 等陆续加入。守卫口径不变：
EXPECTED 必须是 FastAPI app 里全部 /agent 端点的精确集合，新增一个端点却
忘了同步这里，测试就红。断言打在真实 app 路由上，不是文档字符串。
"""

from __future__ import annotations

import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[2]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app.main import create_app  # noqa: E402

EXPECTED = {
    ("POST", "/api/v1/search/agent"),
    ("POST", "/api/v1/contents/agent"),
    ("DELETE", "/api/v1/contents/agent/by-cgid/{client_generated_id}"),
    ("GET", "/api/v1/profile/agent/digest"),
    ("POST", "/api/v1/persons/agent"),
    ("GET", "/api/v1/persons/agent"),
    ("PATCH", "/api/v1/persons/agent/{person_id}"),
    ("DELETE", "/api/v1/persons/agent/{person_id}"),
    ("POST", "/api/v1/echo/agent"),
    ("POST", "/api/v1/memory/agent"),
    ("DELETE", "/api/v1/memory/agent/{entry_id}"),
    ("GET", "/api/v1/memory/agent"),
    ("GET", "/api/v1/persona/agent"),
    # D1/D2/C1/C2 + B2/B5 迁 HTTP（T2/T2b）：文件卡片、导出、关联、收藏写/删
    ("GET", "/api/v1/contents/agent/file"),
    ("POST", "/api/v1/contents/agent/export"),
    ("POST", "/api/v1/contents/agent/collection-link"),
    ("POST", "/api/v1/contents/agent/collection"),
    ("DELETE", "/api/v1/contents/agent/collection/{collection_id}"),
    # C1 双向关联真实读取（G2 · 2026-11-27）：按收藏带出记忆 / 按记忆带出收藏
    ("GET", "/api/v1/contents/agent/collection/{collection_id}/linked"),
    ("GET", "/api/v1/contents/agent/memory/{memory_id}/linked"),
    # #50 App 收藏检索 / #20 事件定位（2026-12-01）：补两个域的读取缺口
    ("GET", "/api/v1/contents/agent/favorites"),
    ("GET", "/api/v1/events/agent"),
}
# EXPECTED 是精确集合：新增任何 /agent 端点都必须同步到这里，否则漂移守卫红。
# PLAN_SIX 保留原始六个业务端点的历史口径，只做子集断言、不做精确断言。
PLAN_SIX = {
    ("POST", "/api/v1/search/agent"),
    ("POST", "/api/v1/contents/agent"),
    ("DELETE", "/api/v1/contents/agent/by-cgid/{client_generated_id}"),
    ("GET", "/api/v1/profile/agent/digest"),
    ("POST", "/api/v1/persons/agent"),
    ("POST", "/api/v1/echo/agent"),
}


def _agent_routes() -> set[tuple[str, str]]:
    app = create_app()
    found: set[tuple[str, str]] = set()
    for route in app.routes:
        # FastAPI wraps include_router() results in ``_IncludedRouter``; the real
        # APIRoute objects live on ``original_router.routes``.
        original = getattr(route, "original_router", None)
        candidates = getattr(route, "routes", None) or getattr(original, "routes", None) or [route]
        for sub in candidates:
            path = getattr(sub, "path", "")
            if "/agent" not in path:
                continue
            for method in getattr(sub, "methods", set()) or set():
                if method in {"GET", "POST", "DELETE", "PUT", "PATCH"}:
                    found.add((method, path))
    return found


def test_agent_route_set_is_exactly_expected():
    routes = _agent_routes()
    missing = EXPECTED - routes
    extra = {r for r in routes if r[1].startswith("/api/v1/") and "agent" in r[1]} - EXPECTED
    assert not missing, f"missing agent endpoints: {missing}"
    assert not extra, f"undocumented agent endpoints: {extra}"


def test_persons_list_get_is_not_a_second_create_path():
    routes = _agent_routes()
    assert ("GET", "/api/v1/persons/agent") in routes
    assert ("POST", "/api/v1/persons/agent") in routes


def test_plan_six_are_all_present():
    assert PLAN_SIX <= _agent_routes()
