"""第 6 项 T03 代发链路契约测试（零 DB）。

钉住四件事：动态身份分流、内部标记守卫、危机等级覆盖、payload 五层字段。
全部只调纯函数 / mock HTTP，不连数据库、不连 agent。
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from app.api import chat_care_helpers as helpers
from app.api.rules import crisis as crisis_rules
from app.core.errors import ApiError
from app.schemas.chat import ChatMessageIn
from starlette.requests import Request


def _request(headers: dict[str, str] | None = None) -> Request:
    raw = [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()]
    return Request({"type": "http", "method": "POST", "path": "/", "headers": raw})


def test_jwt_path_is_unchanged(monkeypatch):
    """没有内部头 → 完全走既有 JWT 依赖，行为与改造前一致。"""
    user = SimpleNamespace(id="jwt-user")
    care_calls: list[object] = []
    monkeypatch.setattr(helpers, "get_current_user", lambda req, cred, db: user)
    monkeypatch.setattr(
        helpers, "get_carescheduler_user", lambda req, db: care_calls.append((req, db)) or user
    )

    actor = helpers._chat_actor(_request(), None, object())
    assert actor == (user, False)
    assert care_calls == []


def test_carescheduler_header_resolves_real_user(monkeypatch):
    """有内部头 → 调 get_carescheduler_user，拿真实 User，不降级到 JWT。"""
    user = SimpleNamespace(id="real-user")
    seen: list[object] = []
    def _must_not_call_jwt(*args, **kwargs):
        raise AssertionError("JWT 依赖不应被调用")

    monkeypatch.setattr(helpers, "get_current_user", _must_not_call_jwt)

    def _fake_care(req, db):
        seen.append((req, db))
        return user

    monkeypatch.setattr(helpers, "get_carescheduler_user", _fake_care)
    request = _request({"X-CareScheduler-Token": "secret"})
    db = object()
    assert helpers._chat_actor(request, None, db) == (user, True)
    assert seen == [(request, db)]


def test_internal_flags_are_rejected_for_plain_users():
    """普通用户传 hidden / care_observation 一律 403，不静默忽略。"""
    for req in (
        ChatMessageIn(content="x", hidden=True),
        ChatMessageIn(content="x", care_observation=True),
        ChatMessageIn(content="x", hidden=True, care_observation=True),
    ):
        with pytest.raises(ApiError) as exc:
            helpers._guard_care_flags(req, False)
        assert exc.value.http == 403

    # 内部身份放行
    helpers._guard_care_flags(ChatMessageIn(content="x", hidden=True, care_observation=True), True)


def test_crisis_level_override_makes_t1_fail_closed():
    """代发文案本身扫不出危机 → 用信号级别的 t1 覆盖，令 check_empathy(crisis=True) 生效。"""
    plain = ChatMessageIn(content="不急着答，我在就好。")
    signal = crisis_rules.scan(plain.content)
    assert signal.level == "none"

    overridden = helpers._resolve_care_crisis_signal(
        ChatMessageIn(content=plain.content, crisis_level="t1"), signal
    )
    assert overridden.level == "t1"
    assert overridden.reason == "care_override:t1"
    assert overridden.resources == signal.resources

    # 非法级别不覆盖（不把"none"当有效覆盖值）
    assert helpers._resolve_care_crisis_signal(
        ChatMessageIn(content=plain.content, crisis_level="bogus"), signal
    ).level == "none"


class _FakeResponse:
    status_code = 200

    def json(self) -> dict:
        return {"reply": "我在"}


class _FakeClient:
    captured: dict = {}

    def __init__(self, **kwargs) -> None:
        pass

    def __enter__(self):
        return self

    def __exit__(self, *args) -> None:
        return None

    def post(self, url, json, headers):
        _FakeClient.captured = {"url": url, "payload": json, "headers": headers}
        return _FakeResponse()


def test_agent_payload_carries_all_care_fields(monkeypatch):
    """backend → agent payload 的第 2 层：三字段齐全且 thread_id 派生不变。"""
    from app.services.external import agent as agent_adapter

    monkeypatch.setattr(agent_adapter.httpx, "Client", _FakeClient)
    result = agent_adapter.call_agent_chat(
        user_id="user-1",
        message="系统转述：今天有点低落",
        conversation_id="conv-1",
        care_observation=True,
        crisis_level="t1",
        cadence_tier="light",
    )
    assert result.text == "我在"
    payload = _FakeClient.captured["payload"]
    assert payload["user_id"] == "user-1"
    assert payload["thread_id"] == "user-1:conv-1"
    assert payload["care_observation"] is True
    assert payload["crisis_level"] == "t1"
    assert payload["cadence_tier"] == "light"


def test_agent_payload_omits_care_fields_for_plain_chat(monkeypatch):
    """旧调用方不发 care 字段 → payload 与改造前逐字一致（无新键）。"""
    from app.services.external import agent as agent_adapter

    monkeypatch.setattr(agent_adapter.httpx, "Client", _FakeClient)
    agent_adapter.call_agent_chat("user-2", "你好", "conv-2")
    payload = _FakeClient.captured["payload"]
    assert "care_observation" not in payload
    assert "crisis_level" not in payload
    assert "cadence_tier" not in payload
