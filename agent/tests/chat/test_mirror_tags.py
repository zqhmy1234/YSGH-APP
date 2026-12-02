"""W3（2026-10-08）：镜像请求把 L3 topics 升出 extra → 契约 tags 字段

backend 只对 source=agent 把 tags 落到 contents.tags_json（App 详情页 chips
唯一数据源）；topics 此前只进 extra 时 App 完全看不见。本文件钉住请求体形态：
有 topics ⇒ body["tags"] 必须带上；无 topics ⇒ 不带该键（不发送垃圾字段）。
"""

from types import SimpleNamespace

import pytest

from tools import memory_tools as mt


class _CaptureClient:
    """替换 backend_client 内的 httpx.Client：捕获统一 client 发出的请求体。"""

    last_json: dict = {}
    last_headers: dict = {}

    class _Resp(SimpleNamespace):
        @property
        def status_code(self):
            return 200

        def json(self):
            return {"data": {"id": "c-1"}}

    def __init__(self, **_k):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def request(self, method, url, json=None, params=None, headers=None):
        type(self).last_json = json or {}
        type(self).last_headers = headers or {}
        return self._Resp(status_code=200, url=url, headers=headers)


@pytest.fixture()
def capture_mirror(monkeypatch):
    # CI 的 agent-gate 在 job 级设了 AGENT_MIRROR_TO_APP="0"；不显式打开的话
    # `_mirror_memory_to_app` 会在发请求前 return，捕获到的 body 恒为 {}。
    import clients.backend_client as bc

    monkeypatch.setenv("AGENT_MIRROR_TO_APP", "1")
    monkeypatch.setattr(mt, "get_backend_client", lambda: bc.BackendClient(base_url="http://test", token="tok"))  # noqa: S106 - synthetic fixture
    from yishu.context import new_context, request_context

    request_context.set(new_context(method="test", user_id="mirror-user"))
    # patch 打在被测函数**下游**的 HTTP 层（client 内部），不是被测函数本体。
    monkeypatch.setattr(bc.httpx, "Client", _CaptureClient)
    yield _CaptureClient
    request_context.set(None)


def test_mirror_sends_topics_as_tags(capture_mirror):
    mt._mirror_memory_to_app(
        "m-1",
        "今天去了香山",
        mood="开心",
        topics=["旅行", "健康"],
        people=None,
        location=None,
        category="事件",
    )
    body = capture_mirror.last_json
    assert body["tags"] == ["旅行", "健康"]
    assert body["source"] == "agent"
    # extra 里仍保留全量（检索 payload 用），tags 是额外的"可见性"通道
    assert body["extra"]["topics"] == ["旅行", "健康"]


def test_mirror_without_topics_omits_tags_key(capture_mirror):
    mt._mirror_memory_to_app(
        "m-2",
        "随手一记",
        mood=None,
        topics=None,
        people=None,
        location=None,
        category=None,
    )
    assert "tags" not in capture_mirror.last_json
