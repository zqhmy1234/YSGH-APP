"""T3 agent 侧：find_file + C1/C2 修复 —— 测试先行（2026-11-27）

钉死的用户可感知承诺：
  · find_file 回文件卡片字段，三态按态说话（not_found/rejected/unavailable）
  · Agent 不把文件正文/字节读进上下文（工具结果只有元数据）
  · C1 参数 memory_id 必须是 m_<12hex> 字符串，走 HTTP、幂等
  · C2 空收藏不给链接；非空 Markdown 按类型分组含标题/正文
  · 工具数 14 → 15（find_file 补位）→ 16（C2 export 重新纳入），与 config.tools 逐项同序
"""

from __future__ import annotations

import json

import pytest

from clients.backend_client import BackendContractError, BackendResponse, BackendUnavailable
from tools.file_tools import build_collection_markdown, find_file
from tools.url_fetch_tools import export_knowledge_collections, link_memory_to_collection


class _FakeBackend:
    """BackendClient 替身：只记录调用与返回，不碰网络。"""

    def __init__(self, response: BackendResponse | None = None, error: Exception | None = None) -> None:
        self.response = response
        self.error = error
        self.calls: list[tuple[str, str, dict]] = []

    def find_file(self, **kwargs) -> BackendResponse:
        self.calls.append(("find_file", "GET", kwargs))
        if self.error:
            raise self.error
        assert self.response is not None
        return self.response

    def link_collection_memory(self, **kwargs) -> BackendResponse:
        self.calls.append(("link_collection_memory", "POST", kwargs))
        if self.error:
            raise self.error
        assert self.response is not None
        return self.response

    def export_markdown(self, **kwargs) -> BackendResponse:
        self.calls.append(("export_markdown", "POST", kwargs))
        if self.error:
            raise self.error
        assert self.response is not None
        return self.response

    def create_collection(self, payload, **kwargs) -> BackendResponse:
        self.calls.append(("create_collection", "POST", dict(payload)))
        if self.error:
            raise self.error
        assert self.response is not None
        return self.response

    def delete_collection(self, **kwargs) -> BackendResponse:
        self.calls.append(("delete_collection", "DELETE", kwargs))
        if self.error:
            raise self.error
        assert self.response is not None
        return self.response


CARD = {
    "content_id": "11111111-1111-4111-8111-111111111111",
    "file_name": "房产证扫描件.pdf",
    "content_type": "pdf",
    "file_kind": "pdf",
    "mime": "application/pdf",
    "created_at": "2026-08-12T10:00:00+00:00",
    "size_bytes": 2_300_000,
    "preview_url": "https://sig/preview",
    "download_url": "https://sig/download",
    "download_only": False,
}


def test_find_file_returns_cards_not_file_bytes(monkeypatch) -> None:
    import tools.file_tools as ft

    fake = _FakeBackend(BackendResponse(200, {"status": "ok", "items": [CARD], "expires_in": 900}))
    monkeypatch.setattr(ft, "get_backend_client", lambda: fake)

    out = json.loads(find_file.invoke({"query": "房产证", "limit": 5}))
    assert out["success"] is True
    assert out["status"] == "ok"
    assert out["items"][0]["file_name"] == "房产证扫描件.pdf"
    assert out["items"][0]["download_url"].startswith("https://")
    # 只回元数据，绝不把 content.text / 原件字节塞进模型上下文
    assert not ({"text", "content", "raw", "data", "bytes"} & set(out["items"][0]))
    assert set(out["items"][0]) <= {
        "content_id",
        "file_name",
        "content_type",
        "file_kind",
        "mime",
        "created_at",
        "size_bytes",
        "preview_url",
        "download_url",
        "download_only",
    }
    assert fake.calls[0][2]["q"] == "房产证"


@pytest.mark.parametrize(
    "status, success",
    [("not_found", False), ("rejected", False), ("unavailable", False)],
)
def test_find_file_failure_states_are_explicit(monkeypatch, status, success) -> None:
    import tools.file_tools as ft

    fake = _FakeBackend(BackendResponse(200, {"status": status, "items": [], "reason": "测试原因"}))
    monkeypatch.setattr(ft, "get_backend_client", lambda: fake)
    out = json.loads(find_file.invoke({"query": "房产证"}))
    assert out["status"] == status
    assert out["success"] is success
    assert out["items"] == []


def test_find_file_backend_down_is_unavailable_not_empty(monkeypatch) -> None:
    import tools.file_tools as ft

    fake = _FakeBackend(error=BackendUnavailable("连接失败"))
    monkeypatch.setattr(ft, "get_backend_client", lambda: fake)
    out = json.loads(find_file.invoke({"query": "房产证"}))
    assert out["status"] == "unavailable"
    assert out["success"] is False
    assert "重试" in out["message"]


def test_link_memory_uses_http_and_string_id(monkeypatch) -> None:
    import tools.url_fetch_tools as uft

    fake = _FakeBackend(BackendResponse(200, {"linked": True, "collection_id": 12, "memory_id": "m_abcdef123456"}))
    monkeypatch.setattr(uft, "get_backend_client", lambda: fake)

    out = json.loads(link_memory_to_collection.invoke({"collection_id": 12, "memory_id": "m_abcdef123456"}))
    assert out["success"] is True
    assert out["memory_id"] == "m_abcdef123456"
    assert fake.calls[0][2] == {"collection_id": 12, "memory_id": "m_abcdef123456"}
    # 不再写旧 related_memory_ids JSON
    assert "related_memory_ids" not in out


@pytest.mark.parametrize("bad", ["123", "m_SHORT", "m_12345", "m_ABCDEFGHIJKL"])
def test_link_memory_rejects_old_integer_ids(monkeypatch, bad) -> None:
    import tools.url_fetch_tools as uft

    fake = _FakeBackend(BackendResponse(200, {}))
    monkeypatch.setattr(uft, "get_backend_client", lambda: fake)
    out = json.loads(link_memory_to_collection.invoke({"collection_id": 12, "memory_id": bad}))
    assert out["success"] is False
    assert "m_" in out["message"]
    assert fake.calls == []


def test_build_collection_markdown_groups_by_type_with_four_elements() -> None:
    rows = [
        {
            "title": "洱海骑行攻略",
            "content_type": "文章",
            "source": "https://example.com/erhai",
            "content": "2026年10月1日，我和李桂芳在洱海边骑行，看到晚霞时很开心。",
            "topics": ["旅行"],
        },
        {
            "title": "复查录音摘录",
            "content_type": "其他",
            "source": "录音",
            "content": "2026年9月3日李桂芳复查血压，医生说稳定，我松了一口气。",
            "topics": ["健康"],
        },
    ]
    md = build_collection_markdown(rows)
    assert "## 文章" in md and "## 其他" in md
    assert "洱海骑行攻略" in md and "李桂芳" in md and "2026年10月1日" in md and "开心" in md
    assert "复查录音摘录" in md and "2026年9月3日" in md and "松了一口气" in md


def test_empty_collection_returns_no_link(monkeypatch) -> None:
    """C2 新契约：空收藏由 backend 重查后报 status=empty，agent 不本地读库。"""
    import tools.url_fetch_tools as uft

    fake = _FakeBackend(BackendResponse(200, {"status": "empty"}))
    monkeypatch.setattr(uft, "get_backend_client", lambda: fake)
    out = json.loads(export_knowledge_collections.invoke({}))
    assert out["success"] is False
    assert out.get("url") is None
    assert "没有可导出" in out["message"]
    assert fake.calls[0][2] == {"scope": "all", "collection_ids": []}


def test_export_uses_backend_presigned_url(monkeypatch) -> None:
    """C2 新契约：agent 发 scope/collection_ids，Markdown 由 backend 拼装并签名。"""
    import tools.url_fetch_tools as uft

    fake = _FakeBackend(BackendResponse(200, {"url": "https://sig/export.md", "expires_in": 900}))
    monkeypatch.setattr(uft, "get_backend_client", lambda: fake)
    out = json.loads(export_knowledge_collections.invoke({}))
    assert out["success"] is True
    assert out["url"] == "https://sig/export.md"
    assert out["expires_in"] == 900
    assert fake.calls[0][2] == {"scope": "all", "collection_ids": []}
    assert "markdown" not in fake.calls[0][2]


def test_b2_save_collection_writes_via_http(monkeypatch) -> None:
    """B2 是写：授权闸在 backend，agent 不得直连 INSERT。"""
    import tools.memory_tools as mt

    fake = _FakeBackend(BackendResponse(200, {"collection_id": 42, "saved": True}))
    monkeypatch.setattr(mt, "get_backend_client", lambda: fake)
    monkeypatch.setattr(mt, "_find_related_collections", lambda *_a, **_k: [])
    monkeypatch.setattr(mt, "_get_user_id", lambda: "22222222-2222-4222-8222-222222222222")

    out = json.loads(
        mt.save_knowledge_collection.invoke(
            {
                "content": "2026年10月1日李桂芳在洱海边很开心",
                "content_type": "文章",
                "title": "洱海骑行",
                "topics": ["旅行"],
            }
        )
    )
    assert out["success"] is True
    assert out["collection_id"] == 42
    assert fake.calls[0][0] == "create_collection"
    assert "user_id" not in fake.calls[0][2]  # 归属由 backend 从 token 取


def test_b5_delete_collection_writes_via_http(monkeypatch) -> None:
    """B5 永久删也走 HTTP；本地直连 DELETE 必须消失。"""
    import tools.url_fetch_tools as uft

    fake = _FakeBackend(BackendResponse(200, {"deleted": True}))
    monkeypatch.setattr(uft, "get_backend_client", lambda: fake)

    out = json.loads(uft.delete_knowledge_collection.invoke({"collection_id": 42}))
    assert out["success"] is True
    assert fake.calls[0][:2] == ("delete_collection", "DELETE")
    assert fake.calls[0][2] == {"collection_id": 42}


def test_backend_contract_error_is_not_reported_as_success(monkeypatch) -> None:
    import tools.file_tools as ft

    fake = _FakeBackend(error=BackendContractError("字段形状错误"))
    monkeypatch.setattr(ft, "get_backend_client", lambda: fake)
    out = json.loads(find_file.invoke({"query": "房产证"}))
    assert out["success"] is False
    assert out["status"] == "unavailable"
